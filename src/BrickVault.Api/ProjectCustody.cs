using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectCustodyCommand
{
    public required Guid CommandId { get; init; }
    public required Guid ProjectId { get; init; }
    public required int ProjectRevision { get; init; }
    public required Guid HoldId { get; init; }
    public required Guid PurchaseId { get; init; }
    public required int ExpectedRevision { get; init; }
    public required Guid SourcePlacementId { get; init; }
    public required Guid SourceLocationId { get; init; }
    public required string ConfirmedSourceLocationCode { get; init; }
    public required Guid DestinationLocationId { get; init; }
    public required string ConfirmedDestinationLocationCode { get; init; }
    public required int Quantity { get; init; }
    public required string Action { get; init; }
    public required bool Inspected { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? ReviewedCatalogRevision { get; init; }
}

internal sealed record ProjectCustodyEvidence(ProjectCustodyCommand Command, Receipt Receipt,
    Guid ReleaseId, Guid? ReplacementHoldId, DateTime OccurredAt);

internal sealed class ProjectCustody(NpgsqlDataSource db)
{
    private static Fault Stale() => new(409, "revision_conflict",
        "Review the latest project, hold, item and purchase before moving these pieces.");

    public async Task<Receipt> Save(ProjectCustodyCommand command, Guid correlationId, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.ProjectId == Guid.Empty || command.ProjectRevision < 1 ||
            command.HoldId == Guid.Empty || command.ExpectedRevision is < 1 or > int.MaxValue - 3 ||
            (command.ReviewedCatalogRevision.HasValue && (!command.Inspected || command.ReviewedCatalogRevision < 1)) ||
            command.Action is not ("checkout" or "return") || command.Inspected != (command.Action == "return"))
            throw new Fault(400, "invalid_hold", "Select a project hold. Inspect the item, color and condition before returning pieces.");

        var reason = command.Inspected ? "Inspected project return" : "Project checkout";
        var transfer = new TransferCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = command.PurchaseId, ExpectedRevision = command.ExpectedRevision + 1,
            SourcePlacementId = command.SourcePlacementId, SourceLocationId = command.SourceLocationId,
            ConfirmedSourceLocationCode = command.ConfirmedSourceLocationCode, DestinationLocationId = command.DestinationLocationId,
            ConfirmedDestinationLocationCode = command.ConfirmedDestinationLocationCode, Quantity = command.Quantity,
            Reason = reason, Backing = []
        };
        transfer.Validate();
        var kind = "project-" + command.Action;
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;

        // Match the lock order of buyer review. A plan edit can change the name,
        // but the original hold keeps its original name and plan revision.
        await using (var purchase = Query(connection, tx, """
            SELECT revision FROM brickvault.purchases WHERE id=$1 AND revision=$2 FOR UPDATE
            """, command.PurchaseId, command.ExpectedRevision))
            if (await purchase.ExecuteScalarAsync(token) is null) throw Stale();
        await using (var project = Query(connection, tx, "SELECT pg_advisory_xact_lock(8503,hashtext($1::text))", command.ProjectId))
            await project.ExecuteNonQueryAsync(token);
        await using var selection = Query(connection, tx, """
            SELECT plan.name FROM brickvault.build_project_revisions plan
            JOIN brickvault.stock_build_holds h ON h.project_id=plan.project_id
            JOIN brickvault.current_build_holds balance ON balance.id=h.id
            JOIN brickvault.placement_positions p ON p.id=h.position_id
            JOIN brickvault.catalog c ON c.id=p.catalog_id AND c.integration_eligible
                AND c.revision=COALESCE($9::integer,p.catalog_revision)
            WHERE plan.project_id=$1 AND plan.revision=$2 AND NOT plan.archived
              AND plan.revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=$1)
              AND h.id=$3 AND h.purchase_id=$4 AND h.position_id=$5 AND h.location_id=$6 AND balance.remaining_quantity>=$7
              AND $8=EXISTS (SELECT FROM brickvault.project_custody WHERE replacement_hold_id=h.id)
              AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases WHERE position_id=p.id AND resolved_by_command_id IS NULL)
              AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions WHERE position_id=p.id)
            FOR SHARE OF c
            """, command.ProjectId, command.ProjectRevision, command.HoldId, command.PurchaseId, command.SourcePlacementId,
            command.SourceLocationId, command.Quantity, command.Inspected,
            Nullable(NpgsqlDbType.Integer, command.ReviewedCatalogRevision));
        if (await selection.ExecuteScalarAsync(token) is not string name) throw Stale();

        try
        {
            var release = new StockHoldReleaseCommand
            {
                CommandId = Guid.NewGuid(), PurchaseId = command.PurchaseId, ExpectedRevision = command.ExpectedRevision,
                HoldId = command.HoldId, Quantity = command.Quantity, Reason = reason
            };
            release.Validate();
            var released = await BuildHolds.Append(connection, tx, release, release.Digest(), Guid.NewGuid(), token);
            var moved = await Transfers.Append(connection, tx, transfer, transfer.Digest(), Guid.NewGuid(), token);
            Receipt? replacement = null;
            if (!command.Inspected)
            {
                var hold = new StockHoldCommand
                {
                    CommandId = Guid.NewGuid(), PurchaseId = command.PurchaseId, ExpectedRevision = moved.Revision,
                    PositionId = moved.EntityId, LocationId = command.DestinationLocationId,
                    ConfirmedLocationCode = command.ConfirmedDestinationLocationCode, Quantity = command.Quantity,
                    Reason = reason, Purpose = name, Project = new(command.ProjectId, command.ProjectRevision)
                };
                hold.Validate();
                replacement = await BuildHolds.Append(connection, tx, hold, hold.Digest(), Guid.NewGuid(), token);
            }
            var receipt = new Receipt(command.CommandId, moved.EntityId, replacement?.Revision ?? moved.Revision, kind, correlationId);
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using var evidence = Query(connection, tx, """
                INSERT INTO brickvault.project_custody(command_id,project_id,project_revision,release_id,transfer_id,replacement_hold_id,inspected,reviewed_catalog_revision)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                """, command.CommandId, command.ProjectId, command.ProjectRevision, released.EntityId, moved.EntityId,
                Nullable(NpgsqlDbType.Uuid, replacement?.EntityId), command.Inspected,
                Nullable(NpgsqlDbType.Integer, command.ReviewedCatalogRevision));
            await evidence.ExecuteNonQueryAsync(token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (ex.ConstraintName == "project_return_identity") { throw Stale(); }
        catch (PostgresException ex) when ((BuildHolds.Rejection(ex) ?? Transfers.Rejection(ex)) is { } fault) { throw fault; }
    }

    public async Task<ProjectCustodyEvidence> Get(Guid projectId, Guid commandId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var evidence = await Rows(connection, tx, """
            SELECT x.project_revision,r.hold_id,r.purchase_id,r.expected_purchase_revision,t.source_position_id,
                   t.source_location_id,t.source_location_code,t.destination_location_id,t.destination_location_code,
                   t.quantity,x.inspected,t.id,c.revision,c.kind,c.correlation_id,r.id,x.replacement_hold_id,a.occurred_at,x.reviewed_catalog_revision
            FROM brickvault.project_custody x JOIN brickvault.stock_build_hold_releases r ON r.id=x.release_id
            JOIN brickvault.placement_transfers t ON t.id=x.transfer_id
            JOIN brickvault.commands c ON c.command_id=x.command_id JOIN brickvault.audit a ON a.command_id=x.command_id
            WHERE x.project_id=$1 AND x.command_id=$2
            """, r => new ProjectCustodyEvidence(new ProjectCustodyCommand
            {
                CommandId = commandId, ProjectId = projectId, ProjectRevision = r.GetInt32(0), HoldId = r.GetGuid(1),
                PurchaseId = r.GetGuid(2), ExpectedRevision = r.GetInt32(3), SourcePlacementId = r.GetGuid(4),
                SourceLocationId = r.GetGuid(5), ConfirmedSourceLocationCode = r.GetString(6),
                DestinationLocationId = r.GetGuid(7), ConfirmedDestinationLocationCode = r.GetString(8),
                Quantity = r.GetInt32(9), Action = r.GetBoolean(10) ? "return" : "checkout", Inspected = r.GetBoolean(10),
                ReviewedCatalogRevision = Optional<int>(r, 18)
            }, new Receipt(commandId, r.GetGuid(11), r.GetInt32(12), r.GetString(13), r.GetGuid(14)),
                r.GetGuid(15), Optional<Guid>(r, 16), r.GetDateTime(17)), token, projectId, commandId);
        return evidence.SingleOrDefault() ?? throw new Fault(404, "unknown_hold_command", "No matching project movement was found.");
    }
}
