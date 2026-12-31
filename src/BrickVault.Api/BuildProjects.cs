using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record BuildProjectLineInput([property: JsonRequired] Guid CatalogId,
    [property: JsonRequired] int CatalogRevision, [property: JsonRequired] int Quantity);

internal sealed record ProjectSubstitution([property: JsonRequired] Guid FromCatalogId, [property: JsonRequired] int FromRevision,
    [property: JsonRequired] Guid ToCatalogId, [property: JsonRequired] int ToRevision,
    [property: JsonRequired] int Quantity, [property: JsonRequired] string Reason);
internal sealed record ProjectColorChange(CatalogRow Original, CatalogRow Replacement, int Quantity, string Reason);
internal sealed record ProjectColorReceipt(Guid CommandId, int Revision, ProjectColorChange Change);
internal sealed record ProjectColorPage(Guid ProjectId, int ThroughRevision, IReadOnlyList<ProjectColorReceipt> Changes, bool More);

internal sealed record ProjectWorkflow([property: JsonRequired] string Status, [property: JsonRequired] string PermanentUse);
internal sealed record ProjectHistoryRow(Guid CommandId, int Revision, string Name, bool Archived, DateTime RecordedAt, ProjectWorkflow? Workflow);
internal sealed record ProjectHistoryPage(Guid ProjectId, int ThroughRevision, IReadOnlyList<ProjectHistoryRow> Entries, bool More);

internal sealed record BuildProjectCommand
{
    internal const int MaxRequestBodyBytes = 128 * 1024;
    public required Guid CommandId { get; init; }
    public required Guid Id { get; init; }
    public required int ExpectedRevision { get; init; }
    public required string Name { get; init; }
    public required int Priority { get; init; }
    public required string Notes { get; init; }
    public required bool Archived { get; init; }
    public required BuildProjectLineInput[] Lines { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public ProjectSubstitution? Substitution { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public ProjectWorkflow? Workflow { get; init; }

    internal void Validate()
    {
        if (CommandId == Guid.Empty || Id == Guid.Empty || ExpectedRevision is < 0 or int.MaxValue ||
            Name is not { Length: >= 1 and <= 120 } || Name != Name.Trim() || Name.Any(char.IsControl) ||
            Notes is not { Length: <= 500 } || Notes != Notes.Trim() || Notes.Any(char.IsControl) ||
            Priority is < 1 or > 999 || Lines is not { Length: >= 1 and <= 500 })
            throw Fault.Invalid();

        if (Workflow is { } workflow && (workflow.Status is not ("planned" or "in-progress" or "paused" or "completed") ||
            workflow.PermanentUse is not ("personal" or "resale" or "undecided")))
            throw Fault.Invalid();
        if (Substitution is { } change && (ExpectedRevision == 0 || Archived ||
            change.FromCatalogId == Guid.Empty || change.ToCatalogId == Guid.Empty || change.FromCatalogId == change.ToCatalogId ||
            change.FromRevision < 1 || change.ToRevision < 1 || change.Quantity is < 1 or > 1_000_000 ||
            change.Reason is not { Length: >= 1 and <= 200 } || change.Reason != change.Reason.Trim() || change.Reason.Any(char.IsControl)))
            throw Fault.Invalid();
        HashSet<Guid> ids = [];
        foreach (var line in Lines)
        {
            if (line is null || line.CatalogId == Guid.Empty || line.CatalogRevision < 1 ||
                line.Quantity is < 1 or > 1_000_000 || !ids.Add(line.CatalogId))
                throw Fault.Invalid();
        }
    }
}

internal sealed record BuildProjectBin(Guid LocationId, string Code, long AvailableQuantity);
internal sealed record BuildProjectPosition(Guid PositionId, Guid LocationId, string Code, Guid PurchaseId,
    string PurchaseReference, string DeliveryReference, long AvailableQuantity);
internal sealed record BuildProjectHold(Guid HoldId, Guid PositionId, Guid LocationId, string Code, Guid PurchaseId,
    string PurchaseReference, string DeliveryReference, int ProjectRevision, int RemainingQuantity, bool Credited,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? PurchaseRevision,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] bool? CheckedOut,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? ShortageId)
{
    internal BuildProjectHold WithoutCustody()
    {
        if (CheckedOut is true)
            throw new Fault(426, "project_custody_upgrade_required", "Update Workbench to review checked-out project pieces.");
        return this with { PurchaseRevision = null, CheckedOut = null, ShortageId = null };
    }
}
internal sealed record ProjectPutawayReceipt(Guid PurchaseId, string PurchaseReference, Guid DeliveryId, string DeliveryReference,
    int IntakeQuantity);
internal sealed record BuildProjectLine(CatalogRow Catalog, int CurrentRevision, long AvailableQuantity, int MissingQuantity,
    int Quantity, IReadOnlyList<BuildProjectBin> Bins, IReadOnlyList<BuildProjectPosition> Positions,
    IReadOnlyList<BuildProjectHold> Holds,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<ProjectPutawayReceipt>? AwaitingPutaway,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] long? OpeningClaimQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? LinkedOpeningQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<ProjectOpeningReservation>? OpeningReservations = null);
internal sealed record BuildProjectRow(Guid Id, Guid CommandId, int Revision, string Name, int Priority, string Notes,
    bool Archived, IReadOnlyList<BuildProjectLine> Lines,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectWorkflow? Workflow,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? UseCommandId = null);
internal sealed record BuildProjectWorkspace(string Scope, DateTime AsOf, bool Complete, IReadOnlyList<BuildProjectRow> Projects)
{
    public BuildProjectWorkspace WithoutWorkflow()
    {
        if (Projects.Any(p => !p.Archived && p.Workflow?.Status is "paused" or "completed"))
            throw new Fault(426, "project_workflow_upgrade_required", "Update Workbench before combining paused or completed builds.");
        return this with { Projects = Projects.Select(p => p with { Workflow = null }).ToArray() };
    }

    // Earlier clients cannot distinguish reserved pieces from the common pool.
    public object WithoutProjectHolds()
    {
        if (Projects.Any(project => project.Lines.Any(line => line.Holds.Count > 0)))
            throw new Fault(426, "project_holds_upgrade_required", "Update Workbench to review project reservations and shortages.");
        return new
        {
            Scope, AsOf, Complete,
            Projects = Projects.Select(p => new
            {
                p.Id, p.CommandId, p.Revision, p.Name, p.Priority, p.Notes, p.Archived,
                Lines = p.Lines.Select(l => new { l.Catalog, l.CurrentRevision, l.AvailableQuantity, l.MissingQuantity, l.Quantity, l.Bins })
            })
        };
    }
}

internal sealed partial class BuildProjects(NpgsqlDataSource db)
{
    private const string Kind = "build-project";
    private sealed record SavedLine(CatalogRow Catalog, int Quantity);
    private sealed record SavedProject(Guid Id, Guid CommandId, int Revision, string Name, int Priority, string Notes,
        bool Archived, SavedLine[] Lines, ProjectWorkflow Workflow, Guid? UseCommandId);

    public async Task<Receipt> Save(BuildProjectCommand command, Guid correlation, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;

        await LockProject(connection, tx, command.Id, token);

        // Keep schema 60 receipts recoverable without allowing new out-of-range priorities.
        if (command.Priority > 10 && !await RetainsOriginal(connection, tx, command, token))
            throw new Fault(400, "invalid_reference", "Choose a priority from 1 to 10. Priority 10 appears first.");

        var receipt = new Receipt(command.CommandId, command.Id, command.ExpectedRevision + 1, Kind, correlation);
        try
        {
            await AppendRevision(connection, tx, command, receipt, digest, token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException error) when (error.ConstraintName is "build_project_revision_conflict" or
            "commands_kind_entity_id_revision_key" or "build_project_revisions_pkey")
        {
            throw new Fault(409, "revision_conflict", "This build project has changed. Reload the current project and review the edit.");
        }
        catch (PostgresException error) when (error.ConstraintName == "project_use_invalid")
        {
            throw new Fault(409, "revision_conflict", "A recorded build can only be archived. Create a separate plan to build it again.");
        }
        catch (PostgresException error) when (error.ConstraintName == "project_holds_outstanding")
        {
            throw new Fault(409, "revision_conflict", "Review the active project holds before reducing requirements, changing items, completing or archiving.");
        }
        catch (PostgresException error) when (error.ConstraintName == "build_project_catalog_stale")
        {
            throw new Fault(409, "revision_conflict", "A selected catalog identity has changed or is unavailable. Review the current item.");
        }
        catch (PostgresException error) when (error.ConstraintName is "build_project_invalid_lines" or "project_color_invalid")
        {
            throw Fault.Invalid();
        }
    }

    private static async Task LockProject(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token)
    {
        // Both plan edits and a physical posting lock before reserving the same next revision.
        await using var project = Query(connection, tx, "SELECT pg_advisory_xact_lock(8503,hashtext($1::text))", id);
        await project.ExecuteNonQueryAsync(token);
    }

    private static async Task AppendRevision(NpgsqlConnection connection, NpgsqlTransaction tx,
        BuildProjectCommand command, Receipt receipt, byte[] digest, CancellationToken token)
    {
        await CommandJournal.Append(connection, tx, receipt, digest, null, token);
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.build_project_revisions(project_id,revision,command_id,name,priority,notes,archived,lines,color_change,build_status,permanent_use)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            """, receipt.EntityId, receipt.Revision, receipt.CommandId, command.Name, command.Priority, command.Notes,
            command.Archived, new NpgsqlParameter { NpgsqlDbType = NpgsqlDbType.Jsonb, Value = JsonSerializer.Serialize(command.Lines, Wire.Json) },
            Nullable(NpgsqlDbType.Jsonb, command.Substitution is null ? null : JsonSerializer.Serialize(command.Substitution, Wire.Json)),
            Nullable(NpgsqlDbType.Text, command.Workflow?.Status), Nullable(NpgsqlDbType.Text, command.Workflow?.PermanentUse));
        await insert.ExecuteNonQueryAsync(token);
    }

    private static async Task<bool> RetainsOriginal(NpgsqlConnection connection, NpgsqlTransaction tx,
        BuildProjectCommand command, CancellationToken token)
    {
        if (command.ExpectedRevision == 0 || command.Substitution is not null ||
            (!command.Archived && command.Workflow?.Status != "paused")) return false;
        await using var query = Query(connection, tx, """
            SELECT lines FROM brickvault.build_project_revisions
            WHERE project_id=$1 AND revision=$2 AND name=$3 AND priority=$4 AND notes=$5 AND NOT archived
              AND ($6 OR (COALESCE(build_status,'planned') IN ('planned','in-progress')
                         AND COALESCE(permanent_use,'undecided')=$7))
            """, command.Id, command.ExpectedRevision, command.Name, command.Priority, command.Notes,
            command.Archived, command.Workflow?.PermanentUse ?? "undecided");
        if (await query.ExecuteScalarAsync(token) is not string prior) return false;
        var lines = JsonSerializer.Deserialize<SavedLine[]>(prior, Wire.Json) ?? throw new InvalidOperationException();
        return lines.Select(line => new BuildProjectLineInput(line.Catalog.Id, line.Catalog.Revision, line.Quantity))
            .SequenceEqual(command.Lines);
    }

    public async Task<ProjectHistoryPage> History(Guid id, int through, int? before, CancellationToken token)
    {
        if (id == Guid.Empty || through < 1 || before is <= 1 || before > through) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var rows = await Rows(connection, tx, """
            SELECT r.command_id,r.revision,r.name,r.archived,a.occurred_at,r.build_status,r.permanent_use
            FROM brickvault.build_project_revisions r JOIN brickvault.audit a USING(command_id)
            WHERE r.project_id=$1 AND r.revision<=$2 AND ($3::integer IS NULL OR r.revision<$3)
              AND EXISTS (SELECT FROM brickvault.build_project_revisions WHERE project_id=$1 AND revision=$2)
            ORDER BY r.revision DESC LIMIT 26
            """, r => new ProjectHistoryRow(r.GetGuid(0), r.GetInt32(1), r.GetString(2), r.GetBoolean(3),
                r.GetDateTime(4), r.IsDBNull(5) ? null : new ProjectWorkflow(r.GetString(5), r.GetString(6))),
            token, id, through, Nullable(NpgsqlDbType.Integer, before));
        if (rows.Count == 0) throw new Fault(404, "invalid_reference", "Choose a saved project revision.");
        await tx.CommitAsync(token);
        return new(id, through, rows.Take(25).ToArray(), rows.Count > 25);
    }

    public async Task<ProjectColorPage> ColorChanges(Guid id, int through, int? before, CancellationToken token)
    {
        if (id == Guid.Empty || through < 1 || before is <= 1 || before > through) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        await using (var check = Query(connection, tx, """
            SELECT 1 FROM brickvault.build_project_revisions WHERE project_id=$1 AND revision=$2
            """, id, through))
            if (await check.ExecuteScalarAsync(token) is null)
                throw new Fault(404, "invalid_reference", "Choose a saved project revision.");
        var rows = await Rows(connection, tx, """
            SELECT command_id,revision,color_change FROM brickvault.build_project_revisions
            WHERE project_id=$1 AND revision<=$2 AND ($3::integer IS NULL OR revision<$3) AND color_change IS NOT NULL
            ORDER BY revision DESC LIMIT 26
            """, r => new ProjectColorReceipt(r.GetGuid(0), r.GetInt32(1),
                JsonSerializer.Deserialize<ProjectColorChange>(r.GetString(2), Wire.Json) ?? throw new InvalidOperationException()),
            token, id, through, Nullable(NpgsqlDbType.Integer, before));
        await tx.CommitAsync(token);
        return new(id, through, rows.Take(25).ToArray(), rows.Count > 25);
    }

    public async Task<BuildProjectWorkspace> Snapshot(CancellationToken token, bool includePutaway = true)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var saved = await Rows(connection, tx, """
            SELECT project_id,command_id,revision,name,priority,notes,archived,lines,
                   COALESCE(build_status,'planned'),COALESCE(permanent_use,'undecided'),
                   (SELECT u.command_id FROM brickvault.project_consumptions u WHERE u.project_id=latest.project_id)
            FROM (SELECT DISTINCT ON (project_id) * FROM brickvault.build_project_revisions ORDER BY project_id,revision DESC) latest
            ORDER BY (priority > 10),priority DESC,name,project_id
            """, r => new SavedProject(r.GetGuid(0), r.GetGuid(1), r.GetInt32(2), r.GetString(3), r.GetInt32(4), r.GetString(5),
                r.GetBoolean(6), JsonSerializer.Deserialize<SavedLine[]>(r.GetString(7), Wire.Json) ?? throw new InvalidOperationException(),
                new ProjectWorkflow(r.GetString(8), r.GetString(9)), Optional<Guid>(r, 10)), token);
        if (saved.Count == 0) return new("build-projects", asOf, true, []);

        var ids = saved.SelectMany(project => project.Lines).Select(line => line.Catalog.Id).Distinct().ToArray();
        var current = (await Rows(connection, tx, """
            SELECT id,revision FROM brickvault.catalog WHERE id=ANY($1)
            """, r => (Id: r.GetGuid(0), Revision: r.GetInt32(1)), token, ids)).ToDictionary(row => row.Id, row => row.Revision);
        var stock = await AvailablePositions(connection, tx, ids, token);
        var unplaced = includePutaway ? await UnplacedReceipts(connection, tx, ids, token) : null;
        var holds = (await LinkedHolds(connection, tx, null, token)).ToLookup(row => row.Key, row => row.Hold);

        var reservations = await OpeningReservations(connection, tx, ids, token);
        // Opening pieces remain protected by the original claims. A project
        // association limits duplicate holds without granting pick or coverage credit.
        var opening = (await Rows(connection, tx, """
            SELECT c.catalog_id,c.catalog_revision,l.project_id,sum(c.quantity)::bigint
            FROM brickvault.project_opening_claims c
            LEFT JOIN brickvault.current_project_opening_links l USING (run_id,claim_id)
            WHERE c.catalog_id=ANY($1)
            GROUP BY c.catalog_id,c.catalog_revision,l.project_id
            """, r => (Key: (r.GetGuid(0),r.GetInt32(1)), Project: r.IsDBNull(2) ? Guid.Empty : r.GetGuid(2),
                        Quantity: r.GetInt64(3)), token, ids)).ToLookup(row => row.Key);

        BuildProjectLine ProjectLine(Guid projectId, SavedLine line)
        {
            var positions = stock[(line.Catalog.Id, line.Catalog.Revision)].ToArray();
            var linked = holds[(projectId, line.Catalog.Id, line.Catalog.Revision)].ToArray();
            var reserved = reservations[(projectId, line.Catalog.Id, line.Catalog.Revision)].ToArray();
            var covered = linked.Where(h => h.Credited).Sum(h => (long)h.RemainingQuantity) +
                reserved.Where(h => h.Credited).Sum(h => (long)h.RemainingQuantity);
            var original = opening[(line.Catalog.Id, line.Catalog.Revision)];
            var totalClaims = original.Sum(c => c.Quantity);
            var associated = original.Where(c => c.Project == projectId).Sum(c => c.Quantity);
            if (associated + reserved.Sum(h => (long)h.RemainingQuantity) + linked.Sum(h => (long)h.RemainingQuantity) > line.Quantity)
                throw OpeningValuation.Incomplete();
            var bins = positions.GroupBy(p => (p.LocationId, p.Code))
                .Select(g => new BuildProjectBin(g.Key.LocationId, g.Key.Code, g.Sum(p => p.AvailableQuantity))).ToArray();
            var available = bins.Sum(bin => bin.AvailableQuantity);
            return new(line.Catalog, current.GetValueOrDefault(line.Catalog.Id), available,
                (int)Math.Max(0, line.Quantity - available - covered), line.Quantity, bins, positions, linked,
                unplaced?[(line.Catalog.Id, line.Catalog.Revision)].ToArray(),
                totalClaims > 0 ? totalClaims : null, associated > 0 ? (int)associated : null,
                reserved.Length == 0 ? null : reserved);
        }

        var projects = saved.Select(project => new BuildProjectRow(project.Id, project.CommandId, project.Revision, project.Name,
            project.Priority, project.Notes, project.Archived, project.Lines.Select(line => ProjectLine(project.Id, line)).ToArray(), project.Workflow, project.UseCommandId)).ToArray();
        return new("build-projects", asOf, true, projects);
    }

    private static async Task<ILookup<(Guid Id, int Revision), ProjectPutawayReceipt>> UnplacedReceipts(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid[] catalogIds, CancellationToken token)
    {
        // Match the original placement guard. Transfers, losses, picks and sales never reopen intake.
        // Unidentified receipts and bags awaiting repair cannot be directed to ordinary putaway.
        var rows = await Rows(connection, tx, """
            SELECT d.catalog_id,d.catalog_revision,b.id,b.reference,d.id,d.reference,(d.quantity-placed.units)::integer
            FROM brickvault.deliveries d JOIN brickvault.purchases b ON b.id=d.purchase_id
            JOIN brickvault.catalog c ON c.id=d.catalog_id AND c.revision=d.catalog_revision AND c.integration_eligible
            CROSS JOIN LATERAL (SELECT COALESCE(sum(p.quantity),0) units FROM brickvault.placements p
                WHERE p.delivery_id=d.id) placed
            WHERE d.catalog_id=ANY($1) AND d.quantity>placed.units
                AND NOT EXISTS (SELECT FROM brickvault.figure_bags f WHERE f.delivery_id=d.id AND NOT f.placed_directly)
            ORDER BY b.reference,d.reference,d.id
            """, r => (Key: (r.GetGuid(0), r.GetInt32(1)), Receipt: new ProjectPutawayReceipt(
                r.GetGuid(2), r.GetString(3), r.GetGuid(4), r.GetString(5), r.GetInt32(6))), token, catalogIds);
        return rows.ToLookup(row => row.Key, row => row.Receipt);
    }

    private static async Task<ILookup<(Guid CatalogId, int Revision), BuildProjectPosition>> AvailablePositions(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid[] catalogIds, CancellationToken token)
    {
        // Use the same receipt position balances and exclusions as BuildHolds.Snapshot.
        var positions = await Rows(connection, tx, """
            WITH available AS (
                SELECT p.catalog_id,p.catalog_revision,p.location_id,p.id,p.purchase_id,p.delivery_id,p.quantity::bigint
                    - COALESCE((SELECT sum(b.quantity) FROM brickvault.current_offer_backing b WHERE b.placement_id=p.id),0)
                    - COALESCE((SELECT sum(h.remaining_quantity) FROM brickvault.current_build_holds h WHERE h.position_id=p.id),0)
                    - COALESCE((SELECT q.quantity FROM brickvault.current_position_quarantine q WHERE q.position_id=p.id),0)
                    - COALESCE((SELECT b.quantity FROM brickvault.current_buyer_reservation_totals b WHERE b.position_id=p.id),0) AS units
                FROM brickvault.current_placement_stock p JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.revision=p.catalog_revision
                WHERE p.catalog_id=ANY($1) AND p.quantity>0 AND c.integration_eligible
                  AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases s WHERE s.position_id=p.id AND s.resolved_by_command_id IS NULL)
                  AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions b WHERE b.position_id=p.id)
            )
            SELECT a.catalog_id,a.catalog_revision,a.id,l.id,l.code,b.id,b.reference,d.reference,a.units
            FROM available a JOIN brickvault.locations l ON l.id=a.location_id
            JOIN brickvault.purchases b ON b.id=a.purchase_id JOIN brickvault.deliveries d ON d.id=a.delivery_id
            WHERE a.units>0 ORDER BY l.code,l.id,b.reference,d.reference,a.id
            """, r => (Key: (r.GetGuid(0), r.GetInt32(1)), Position: new BuildProjectPosition(r.GetGuid(2), r.GetGuid(3),
                r.GetString(4), r.GetGuid(5), r.GetString(6), r.GetString(7), r.GetInt64(8))), token, catalogIds);
        return positions.ToLookup(row => row.Key, row => row.Position);
    }
}
