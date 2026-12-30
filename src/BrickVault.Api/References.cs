using System.Data;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed class References(NpgsqlDataSource db)
{
    public async Task<Receipt> Save(ReferenceCommand request, Guid correlationId, CancellationToken token)
    {
        request.Validate();
        var kind = request is CatalogCommand ? "catalog" : "location";
        var digest = request.Digest(kind);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);

        if (await CommandJournal.Replay(connection, tx, request.CommandId, digest, token) is { } replay)
            return replay;

        if (request is CatalogCommand { VariantOf: { } origin } sibling)
        {
            // Check after replay and hold the source revision stable until the insert commits.
            await using var check = Query(connection, tx, """
                SELECT 1 FROM brickvault.catalog
                WHERE id=$1 AND revision=$2 AND integration_eligible AND item_type='part' AND color_state='known'
                    AND source=$3 AND item_number=$4 AND variant IS NOT DISTINCT FROM $5
                    AND name=$6 AND completeness=$7 AND (color_id<>$8 OR condition<>$9)
                FOR SHARE
                """, origin.CatalogId, origin.Revision, sibling.Source, sibling.ItemNumber,
                Nullable(NpgsqlDbType.Text, sibling.Variant), sibling.Name, sibling.Completeness,
                sibling.ColorId!.Value, sibling.Condition);
            if (await check.ExecuteScalarAsync(token) is null) throw Fault.Conflict();
        }

        var id = request.Id ?? Guid.NewGuid();
        int revision;
        try
        {
            await using var write = request switch
            {
                CatalogCommand catalog => WriteCatalog(connection, tx, id, catalog),
                LocationCommand location => WriteLocation(connection, tx, id, location),
                _ => throw new InvalidOperationException()
            };
            revision = (await write.ExecuteScalarAsync(token)) is int version ? version : throw Fault.Conflict();
        }
        catch (PostgresException ex) when (request is LocationCommand &&
            ex.ConstraintName is "duplicate_location_label" or "locations_code_key")
        {
            throw LocationRegistry.DuplicateLabel();
        }
        catch (PostgresException ex) when (ex.SqlState == PostgresErrorCodes.UniqueViolation)
        {
            throw new Fault(409, "duplicate_reference", "A reference already uses that identity or location code.");
        }
        var receipt = new Receipt(request.CommandId, id, revision, kind, correlationId);
        await CommandJournal.Append(connection, tx, receipt, digest, "record-reference", token);
        await tx.CommitAsync(token);
        return receipt;
    }

    private static NpgsqlCommand WriteCatalog(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        CatalogCommand c)
    {
        object[] values = [id, c.ItemType, c.ItemNumber, Nullable(NpgsqlDbType.Text, c.Variant), c.Name,
            Nullable(NpgsqlDbType.Integer, c.ColorId), c.ColorState, c.Condition, c.Completeness, c.Source, c.License, c.Mapping];
        if (c.ExpectedRevision == 0)
            return Query(connection, tx, """
                INSERT INTO brickvault.catalog(id,item_type,item_number,variant,name,color_id,color_state,condition,
                    completeness,source,license,mapping,revision)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,1) RETURNING revision
                """, values);
        return Query(connection, tx, """
            UPDATE brickvault.catalog SET item_type=$2,item_number=$3,variant=$4,name=$5,color_id=$6,color_state=$7,
                condition=$8,completeness=$9,source=$10,license=$11,mapping=$12,revision=revision+1
            WHERE id=$1 AND revision=$13 RETURNING revision
            """, [..values,c.ExpectedRevision]);
    }

    private static NpgsqlCommand WriteLocation(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        LocationCommand c) => c.ExpectedRevision == 0
        ? Query(connection, tx, """
            INSERT INTO brickvault.locations(id,code,name,revision) VALUES ($1,$2,$3,1) RETURNING revision
            """, id, c.Code.ToUpperInvariant(), c.Name)
        : Query(connection, tx, """
            UPDATE brickvault.locations SET code=$2,name=$3,revision=revision+1 WHERE id=$1 AND revision=$4 RETURNING revision
            """, id, c.Code.ToUpperInvariant(), c.Name, c.ExpectedRevision);

    private static async Task<ReferenceExport> Snapshot(NpgsqlConnection connection, NpgsqlTransaction tx,
        bool exported, CancellationToken token)
    {
        await using var timestamp = Query(connection, tx, "SELECT transaction_timestamp()");
        var asOf = (DateTime)(await timestamp.ExecuteScalarAsync(token))!;
        const string fields = """
            SELECT id,revision,item_type,item_number,variant,name,color_id,color_state,condition,completeness,source,
                license,mapping,integration_eligible FROM brickvault.catalog
            """;
        // Reference exports omit material with unresolved or restricted rights. They contain no session or audit data.
        var sql = fields + (exported ? " WHERE license IN ('operator-owned','permitted')" : "") +
            " ORDER BY item_type,item_number,id";
        var catalog = await Rows(connection, tx, sql, r => ReadCatalog(r, 0), token);
        var locations = await Rows(connection, tx, "SELECT id,revision,code,name FROM brickvault.locations ORDER BY code,id",
            r => new LocationRow(r.GetGuid(0), r.GetInt32(1), r.GetString(2), r.GetString(3)), token);
        return new ReferenceExport("foundation-reference", asOf, true, catalog, locations);
    }

    internal static CatalogRow ReadCatalog(NpgsqlDataReader r, int offset) =>
        new(r.GetGuid(offset), r.GetInt32(offset + 1), r.GetString(offset + 2), r.GetString(offset + 3),
            r.IsDBNull(offset + 4) ? null : r.GetString(offset + 4), r.GetString(offset + 5),
            Optional<int>(r, offset + 6), r.GetString(offset + 7), r.GetString(offset + 8), r.GetString(offset + 9),
            r.GetString(offset + 10), r.GetString(offset + 11), r.GetString(offset + 12), r.GetBoolean(offset + 13));

    public async Task<ReferenceExport> Export(CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        return await Snapshot(connection, tx, true, token);
    }

    public async Task<Workspace> Workspace(CancellationToken token, bool allAudit = false, bool acceptSetInspections = false,
        bool acceptInvoiceComponents = false)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var snapshot = await Snapshot(connection, tx, false, token);
        var audit = await Rows(connection, tx, """
            SELECT c.command_id,c.entity_id,c.revision,c.kind,c.correlation_id,a.actor,a.occurred_at
            FROM brickvault.audit a JOIN brickvault.commands c USING (command_id)
            WHERE c.kind IN ('catalog','location')
               OR ($1 AND (c.kind IN ('purchase','delivery','putaway','offer') OR ($2 AND c.kind='set-inspection')
                        OR ($3 AND c.kind='invoice-component')))
            ORDER BY a.occurred_at DESC,c.command_id
            """, r => new AuditRow(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetString(3),r.GetGuid(4),
                r.GetString(5),r.GetDateTime(6)), token, allAudit, acceptSetInspections, acceptInvoiceComponents);
        var health = await Worker.Health(connection, tx, token);
        return new Workspace(snapshot.Scope, snapshot.AsOf, snapshot.Complete, snapshot.Catalog, snapshot.Locations, audit, health);
    }

    public async Task<Diagnostic> Diagnostic(Guid correlationId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var cmd = Query(connection, null, """
            SELECT c.command_id,c.entity_id,c.revision,c.kind,c.correlation_id,j.status,j.payload_version,e.processed_at,
                parent.command_id,parent.correlation_id
            FROM brickvault.commands c
            LEFT JOIN brickvault.stock_part_out_outputs o ON o.child_command_id=c.command_id
            LEFT JOIN brickvault.stock_part_outs p ON p.id=o.part_out_id
            LEFT JOIN brickvault.figure_inputs i ON i.command_id=c.command_id
            LEFT JOIN brickvault.figure_repairs f ON f.id=i.repair_id
            LEFT JOIN brickvault.commands parent ON parent.command_id=coalesce(p.command_id,f.command_id)
            JOIN brickvault.jobs j ON j.command_id=COALESCE(parent.command_id,c.command_id)
            LEFT JOIN brickvault.job_effects e ON e.command_id=j.command_id WHERE c.correlation_id=$1
            """, correlationId);
        await using var r = await cmd.ExecuteReaderAsync(token);
        if (!await r.ReadAsync(token)) throw new Fault(404, "unknown_command", "No command has that correlation ID.");
        return new Diagnostic(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetString(3),r.GetGuid(4),
            r.GetString(5),r.GetInt32(6),Optional<DateTime>(r,7),Optional<Guid>(r,8),Optional<Guid>(r,9));
    }
}
