using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectOpeningLinkCommand(
    [property: JsonRequired] Guid CommandId, [property: JsonRequired] int ExpectedRevision,
    [property: JsonRequired] string Action, [property: JsonRequired] Guid ProjectId,
    [property: JsonRequired] int ProjectRevision, [property: JsonRequired] Guid CatalogId,
    [property: JsonRequired] int CatalogRevision, [property: JsonRequired] Guid RunId,
    [property: JsonRequired] Guid ClaimId, [property: JsonRequired] Guid SourceProjectId,
    [property: JsonRequired] Guid PositionId, [property: JsonRequired] Guid LocationId,
    [property: JsonRequired] int Quantity, [property: JsonRequired] string ConfirmedBinCode,
    [property: JsonRequired] string ConfirmedProjectNumber, [property: JsonRequired] string Reason)
{
    internal void Validate()
    {
        if (CommandId == Guid.Empty || Action is not ("link" or "unlink") || ExpectedRevision is < 0 or int.MaxValue ||
            ProjectId == Guid.Empty || ProjectRevision <= 0 || CatalogId == Guid.Empty || CatalogRevision <= 0 ||
            RunId == Guid.Empty || ClaimId == Guid.Empty || SourceProjectId == Guid.Empty ||
            PositionId == Guid.Empty || LocationId == Guid.Empty || Quantity is < 1 or > 1000000 ||
            !OpeningPickCommand.Label(ConfirmedBinCode, 48) || !OpeningPickCommand.Label(ConfirmedProjectNumber, 40) ||
            !OpeningPickCommand.Label(Reason, 200)) throw Fault.Invalid();
    }
}

internal sealed record ProjectOpeningLinkEvidence(ProjectOpeningLinkCommand Command, Receipt Receipt, DateTime RecordedAt);
internal sealed record ProjectOpeningDecision(Guid CommandId, string Action, DateTime RecordedAt, string Reason, string ProjectName);
internal sealed record ProjectOpeningHold(Guid RunId, Guid ClaimId, Guid SourceProjectId, Guid PositionId,
    Guid LocationId, string BinCode, string ProjectNumber, string ClaimNumber, int Quantity, string InventoryId,
    int Revision, Guid? LinkedProjectId, string? LinkedProjectName, int? LinkedProjectRevision, string Action, string Message,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectOpeningDecision? LatestChange);
internal sealed record ProjectOpeningHolds(Guid ProjectId, int ProjectRevision, Guid CatalogId, int CatalogRevision,
    DateTime AsOf, bool Complete, IReadOnlyList<ProjectOpeningHold> Rows, Guid? NextAfter);

internal sealed partial class BuildProjects
{
    private const string OpeningLinkKind = "project-opening-link";

    public async Task<ProjectOpeningHolds> OpeningHolds(Guid projectId, int projectRevision, Guid catalogId,
        int catalogRevision, Guid? after, CancellationToken token)
    {
        if (projectId == Guid.Empty || catalogId == Guid.Empty || projectRevision < 1 || catalogRevision < 1 || after == Guid.Empty)
            throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var plans = await Rows(connection, tx, """
            SELECT revision,archived OR build_status IS NOT DISTINCT FROM 'completed',
                   (SELECT (line->>'quantity')::integer FROM jsonb_array_elements(lines) line
                    WHERE line#>>'{catalog,id}'=$2::uuid::text AND line#>>'{catalog,revision}'=$3::integer::text),
                   EXISTS (SELECT FROM brickvault.catalog WHERE id=$2 AND revision=$3 AND integration_eligible)
            FROM brickvault.build_project_revisions WHERE project_id=$1 ORDER BY revision DESC LIMIT 1
            """, r => (Revision: r.GetInt32(0), Closed: r.GetBoolean(1), Required: r.IsDBNull(2) ? 0 : r.GetInt32(2),
                        Current: r.GetBoolean(3)), token, projectId, catalogId, catalogRevision);
        if (plans.Count == 0) throw new Fault(404, "invalid_reference", "Choose a saved project.");
        var plan = plans[0];
        if (plan.Revision != projectRevision || plan.Closed || plan.Required <= 0)
            throw new Fault(409, "revision_conflict", "Refresh this project and choose its current saved requirement.");

        // Every claim on a selected position must balance, even when its owner is
        // on a different page. Opening stock never joins the pool of receipt stock.
        var stock = new Dictionary<Guid, FinancialOpeningPosition>();
        await foreach (var row in OpeningValuation.Read(connection, tx, token, catalogId: catalogId, catalogRevision: catalogRevision))
            if (row.Position.BuildQuantity > 0) stock.Add(row.Position.PositionId, row.Position);
        var totals = await Rows(connection, tx, """
            SELECT c.position_id,sum(c.quantity)::bigint,coalesce(sum(c.quantity) FILTER (WHERE c.project_id=$3),0)::bigint
            FROM (
                SELECT c.position_id,c.quantity,l.project_id
                FROM brickvault.project_opening_claims c LEFT JOIN brickvault.current_project_opening_links l USING(run_id,claim_id)
                WHERE c.catalog_id=$1 AND c.catalog_revision=$2
                UNION ALL
                SELECT position_id,remaining_quantity,project_id FROM brickvault.current_project_opening_reservations
                WHERE catalog_id=$1 AND catalog_revision=$2
            ) c GROUP BY c.position_id
            """, r => (Position: r.GetGuid(0), Total: r.GetInt64(1), Linked: r.GetInt64(2)), token, catalogId, catalogRevision, projectId);
        if (totals.Count != stock.Count || totals.Any(t => !stock.TryGetValue(t.Position, out var p) || t.Total != p.BuildQuantity))
            throw OpeningValuation.Incomplete();
        var receipts = await LinkedHolds(connection, tx, projectId, token);
        var remaining = plan.Required - totals.Sum(t => t.Linked) - receipts
            .Where(r => r.Key == (projectId, catalogId, catalogRevision)).Sum(r => (long)r.Hold.RemainingQuantity);
        if (remaining < 0) throw OpeningValuation.Incomplete();

        var claims = await Rows(connection, tx, """
            SELECT c.run_id,c.claim_id,c.source_project_id,c.position_id,c.location_id,c.bin_code,
                   c.project_number,c.claim_number,c.quantity,c.eligible,
                   last.revision,last.command_id,last.action,last.recorded_at,last.reason,original.name,
                   active.project_id,current_plan.name,active.project_revision,
                   EXISTS (SELECT FROM brickvault.current_project_opening_links other
                           WHERE other.run_id=c.run_id AND other.source_project_id=c.source_project_id AND other.project_id<>$4)
            FROM brickvault.project_opening_claims c
            LEFT JOIN LATERAL (SELECT * FROM brickvault.project_opening_links e
                WHERE (e.run_id,e.claim_id)=(c.run_id,c.claim_id) ORDER BY revision DESC LIMIT 1) last ON true
            LEFT JOIN brickvault.build_project_revisions original
                ON (original.project_id,original.revision)=(last.project_id,last.project_revision)
            LEFT JOIN brickvault.current_project_opening_links active ON (active.run_id,active.claim_id)=(c.run_id,c.claim_id)
            LEFT JOIN LATERAL (SELECT name FROM brickvault.build_project_revisions
                WHERE project_id=active.project_id ORDER BY revision DESC LIMIT 1) current_plan ON true
            WHERE c.catalog_id=$1 AND c.catalog_revision=$2 AND ($3::uuid IS NULL OR c.claim_id>$3)
            ORDER BY c.claim_id LIMIT 26
            """, r =>
        {
            var position = stock[r.GetGuid(3)];
            if (position.RunId != r.GetGuid(0) || position.LocationId != r.GetGuid(4) || position.BinCode != r.GetString(5))
                throw OpeningValuation.Incomplete();
            var quantity = r.GetInt32(8);
            Guid? linked = r.IsDBNull(16) ? null : r.GetGuid(16);
            var (action, message) = linked == projectId ? ("unlink", "Linked to this project. Unlinking leaves the original hold protected.") :
                linked.HasValue ? ("review", "This hold belongs to another saved project.") :
                r.GetBoolean(19) ? ("review", "Another hold from the same legacy project is linked to a different project.") :
                !plan.Current ? ("review", "Review the catalog change before linking.") :
                position.CountShortageOpen is true ? ("review", "Resolve the bin count before linking.") :
                !r.GetBoolean(9) ? ("review", "Check the original hold and bin before linking.") :
                quantity > remaining ? ("review", "The whole hold exceeds the unreserved requirement.") :
                ("link", "Verify the original project and bin before linking this hold.");
            return new ProjectOpeningHold(position.RunId, r.GetGuid(1), r.GetGuid(2), position.PositionId, position.LocationId,
                position.BinCode, r.GetString(6), r.GetString(7), quantity, position.InventoryId,
                r.IsDBNull(10) ? 0 : r.GetInt32(10), linked, linked.HasValue ? r.GetString(17) : null,
                linked.HasValue ? r.GetInt32(18) : null, action, message,
                r.IsDBNull(10) ? null : new(r.GetGuid(11), r.GetString(12), r.GetDateTime(13), r.GetString(14), r.GetString(15)));
        }, token, catalogId, catalogRevision, Nullable(NpgsqlDbType.Uuid, after), projectId);
        await tx.CommitAsync(token);
        return new(projectId, projectRevision, catalogId, catalogRevision, asOf, true,
            claims.Take(25).ToArray(), claims.Count > 25 ? claims[24].ClaimId : null);
    }

    public async Task<Receipt> SaveOpeningLink(ProjectOpeningLinkCommand command, Guid correlationId, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(OpeningLinkKind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        foreach (var sql in new[] { "SELECT pg_advisory_xact_lock_shared(471139,145)",
            "SELECT pg_advisory_xact_lock(471139,65)", "SELECT pg_advisory_xact_lock(471139,66)" })
        {
            await using var guard = Query(connection, tx, sql);
            await guard.ExecuteNonQueryAsync(token);
        }
        // Buyer releases acquire the order and allocation locks before the project lock.
        await LockProject(connection, tx, command.ProjectId, token);
        var receipt = new Receipt(command.CommandId, command.ClaimId, command.ExpectedRevision + 1, OpeningLinkKind, correlationId);
        try
        {
            if (command.Action == "link")
            {
                var found = false;
                await foreach (var row in OpeningValuation.Read(connection, tx, token, positionId: command.PositionId))
                {
                    if (found || row.CatalogId != command.CatalogId || row.CatalogRevision != command.CatalogRevision ||
                        row.Position.RunId != command.RunId || row.Position.LocationId != command.LocationId ||
                        row.Position.BuildQuantity < command.Quantity || row.Position.CountShortageOpen) throw OpeningLinkConflict();
                    found = true;
                }
                if (!found) throw OpeningLinkConflict();
            }
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.project_opening_links(command_id,run_id,claim_id,revision,action,position_id,
                    location_id,project_id,project_revision,catalog_id,catalog_revision,source_project_id,quantity,
                    confirmed_bin_code,confirmed_project_number,reason)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
                """, command.CommandId, command.RunId, command.ClaimId, receipt.Revision, command.Action, command.PositionId,
                command.LocationId, command.ProjectId, command.ProjectRevision, command.CatalogId, command.CatalogRevision,
                command.SourceProjectId, command.Quantity, command.ConfirmedBinCode, command.ConfirmedProjectNumber, command.Reason);
            await insert.ExecuteNonQueryAsync(token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName is "project_hold_limit" or "commands_kind_entity_id_revision_key" ||
            e.ConstraintName?.StartsWith("project_opening_", StringComparison.Ordinal) == true)
        {
            throw e.ConstraintName switch
            {
                "project_opening_confirmation" => new Fault(409, "project_opening_confirmation",
                    "Confirm the original project number and the exact bin label."),
                "project_hold_limit" => new Fault(409, "project_hold_limit", "This hold would exceed the project requirement."),
                _ => OpeningLinkConflict()
            };
        }
    }

    private static Fault OpeningLinkConflict() => new(409, "project_opening_stale",
        "Refresh the project and verify the original hold, its owner, bin and quantity before trying again.");

    public async Task<ProjectOpeningLinkEvidence> OpeningLink(Guid projectId, Guid commandId, CancellationToken token)
    {
        if (projectId == Guid.Empty || commandId == Guid.Empty) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var evidence = await Rows(connection, tx, """
            SELECT e.revision,e.action,e.project_revision,e.catalog_id,e.catalog_revision,e.run_id,e.claim_id,
                   e.source_project_id,e.position_id,e.location_id,e.quantity,e.confirmed_bin_code,
                   e.confirmed_project_number,e.reason,e.recorded_at,c.correlation_id
            FROM brickvault.project_opening_links e JOIN brickvault.commands c USING(command_id)
            WHERE e.project_id=$1 AND e.command_id=$2 AND c.kind='project-opening-link'
              AND (c.entity_id,c.revision)=(e.claim_id,e.revision)
            """, r => new ProjectOpeningLinkEvidence(
                new(commandId, r.GetInt32(0)-1, r.GetString(1), projectId, r.GetInt32(2), r.GetGuid(3), r.GetInt32(4),
                    r.GetGuid(5), r.GetGuid(6), r.GetGuid(7), r.GetGuid(8), r.GetGuid(9), r.GetInt32(10),
                    r.GetString(11), r.GetString(12), r.GetString(13)),
                new(commandId, r.GetGuid(6), r.GetInt32(0), OpeningLinkKind, r.GetGuid(15)), r.GetDateTime(14)),
            token, projectId, commandId);
        await tx.CommitAsync(token);
        return evidence.SingleOrDefault() ?? throw new Fault(404, "unknown_project_opening_link",
            "This project has no opening hold decision for that command.");
    }
}
