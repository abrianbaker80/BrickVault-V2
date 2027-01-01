using System.Data;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedOwnershipCommand(Guid CommandId, Guid PositionId, int ExpectedRevision,
    [property: JsonRequired] int ExpectedInspectionVersion, int ExpectedDraftVersion,
    [property: JsonRequired] int ExpectedOwnershipVersion, string Action, Guid OfferId,
    Guid LocationId, string ConfirmedLocationCode, Guid CatalogId, int CatalogRevision,
    string Currency, int UnitPriceMinor, Guid SweepId, string InventoryId, string Description, string Reason,
    [property: JsonRequired] bool Confirmed,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents = null)
{
    internal long Validate()
    {
        static bool Text(string? value, int max) => value is { Length: > 0 } && value.Length <= max &&
            value == value.Trim() && !value.Any(char.IsControl);
        if (!Confirmed || CommandId == Guid.Empty || PositionId == Guid.Empty || OfferId == Guid.Empty ||
            LocationId == Guid.Empty || CatalogId == Guid.Empty || SweepId == Guid.Empty ||
            ExpectedRevision is < 1 or int.MaxValue || ExpectedInspectionVersion < 0 ||
            ExpectedDraftVersion is < 1 or int.MaxValue || ExpectedOwnershipVersion is < 0 or int.MaxValue ||
            Action is not ("bind" or "retire") || CatalogRevision < 1 || UnitPriceMinor is < 1 or > 100_000_000 ||
            Currency != "USD" || Description is null or { Length: > 4096 } ||
            !Text(ConfirmedLocationCode, 48) || !Text(Reason, 240) || !OrderRevisions.ParseOrderId(InventoryId, out var id))
            throw new Fault(400, "invalid_finished_ownership", "Check the inventory ID, observed terms, bin and confirmation.");
        return id;
    }
}

internal sealed record FinishedOwnershipRow(FinishedOwnershipCommand Command, int Version, Guid CorrelationId, DateTime RecordedAt);
internal sealed record FinishedOwnershipHistory(Guid PositionId, int OwnershipVersion, List<FinishedOwnershipRow> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? NextBefore);

internal sealed partial class LotOwnership
{
    internal const string FinishedHeader = "X-BrickVault-Finished-Ownership";
    internal static Fault FinishedConflict() => new(409, "finished_ownership_conflict",
        "Check the listing, buyer orders and current unit. Retire the link only after verifying stockroom custody.");

    internal static void RequireOwnership(HttpContext context)
    {
        ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
        FinishedDrafts.Require(context);
        if (context.Request.Headers[FinishedHeader] != "1")
            throw new Fault(426, "finished_ownership_upgrade_required", "Update Workbench to review finished listing ownership.");
    }

    internal async Task<Receipt> SaveFinished(FinishedOwnershipCommand command, Guid correlation, CancellationToken token)
    {
        const string kind = "finished-ownership";
        var inventoryId = command.Validate();
        var digest = LotOwnershipRules.Digest(kind, command);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        var version = command.ExpectedOwnershipVersion + 1;
        var receipt = new Receipt(command.CommandId, command.PositionId, version, kind, correlation);
        try
        {
            // Order collector, shared lot ownership, inventory collector, then the physical unit.
            foreach (var key in new[] { 65, 66, 63 })
            {
                await using var gate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,$1)", key);
                await gate.ExecuteNonQueryAsync(token);
            }
            var draft = await FinishedDrafts.Active(connection, tx, command.PositionId, command.OfferId, token,
                command.Action == "retire" ? inventoryId : null);
            if (draft.Stock != command.ExpectedRevision || draft.Version != command.ExpectedDraftVersion ||
                draft.Inspection != command.ExpectedInspectionVersion || draft.Location != command.LocationId ||
                draft.Catalog.Id != command.CatalogId || draft.Catalog.Revision != command.CatalogRevision ||
                draft.Currency != command.Currency || draft.Price != command.UnitPriceMinor || draft.Contents != command.SetContents)
                throw FinishedConflict();

            // The insertion guard rechecks the exact two-scope observation, terms, competing
            // owners, current buyer evidence and physical label under the same locks.
            await using var write = Query(connection, tx, """
                INSERT INTO brickvault.finished_ownership_events(command_id,position_id,version,action,offer_id,
                    draft_version,stock_revision,inspection_version,location_id,location_code,sweep_id,inventory_id,
                    description,set_contents,reason)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                """, command.CommandId, command.PositionId, version, command.Action, command.OfferId,
                command.ExpectedDraftVersion, command.ExpectedRevision, command.ExpectedInspectionVersion, command.LocationId,
                command.ConfirmedLocationCode, command.SweepId, inventoryId, command.Description,
                SetContents.Parameter(command.SetContents), command.Reason);
            await write.ExecuteNonQueryAsync(token);
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_ownership_conflict" or "finished_ownership_label")
        {
            throw FinishedConflict();
        }
        catch (Fault fault) when (fault.Code == "finished_draft_conflict") { throw FinishedConflict(); }
    }

    internal async Task<FinishedOwnershipHistory> FinishedHistory(Guid positionId, int? before, CancellationToken token)
    {
        if (positionId == Guid.Empty || before is < 2) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        await using var get = Query(connection, tx, """
            SELECT coalesce(b.version,0) FROM brickvault.project_outputs o
            LEFT JOIN brickvault.current_finished_ownership b ON b.position_id=o.command_id WHERE o.command_id=$1
            """, positionId);
        if (await get.ExecuteScalarAsync(token) is not int version)
            throw new Fault(404, "unknown_finished_item", "This finished item could not be found.");
        var rows = await Rows(connection, tx, """
            SELECT e.command_id,e.stock_revision,e.inspection_version,e.draft_version,e.version,e.action,e.offer_id,
                e.location_id,e.location_code,d.catalog_id,d.catalog_revision,d.currency,d.unit_price_minor,
                e.sweep_id,e.inventory_id::text,e.description,e.reason,e.set_contents,c.correlation_id,e.recorded_at
            FROM brickvault.finished_ownership_events e
            JOIN brickvault.commands c ON c.command_id=e.command_id
            JOIN brickvault.finished_draft_events d ON d.command_id=e.offer_id
            WHERE e.position_id=$1 AND ($2::integer IS NULL OR e.version<$2)
            ORDER BY e.version DESC LIMIT 26
            """, r => new FinishedOwnershipRow(new FinishedOwnershipCommand(r.GetGuid(0), positionId, r.GetInt32(1),
                r.GetInt32(2), r.GetInt32(3), r.GetInt32(4)-1, r.GetString(5), r.GetGuid(6), r.GetGuid(7), r.GetString(8),
                r.GetGuid(9), r.GetInt32(10), r.GetString(11), r.GetInt32(12), r.GetGuid(13), r.GetString(14), r.GetString(15),
                r.GetString(16), true, SetContents.Read(r, 17)), r.GetInt32(4), r.GetGuid(18), r.GetDateTime(19)),
            token, positionId, Nullable(NpgsqlDbType.Integer, before));
        int? next = null;
        if (rows.Count > 25)
        {
            rows.RemoveAt(25);
            next = rows[^1].Version;
        }
        return new(positionId, version, rows, next);
    }
}
