using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedDraftCommand(Guid CommandId, Guid PositionId, int ExpectedRevision,
    [property: JsonRequired] int ExpectedInspectionVersion, [property: JsonRequired] int ExpectedDraftVersion,
    string Action, Guid OfferId, Guid LocationId, string ConfirmedLocationCode, Guid CatalogId, int CatalogRevision,
    string Currency, int UnitPriceMinor, string Reason, [property: JsonRequired] bool Confirmed,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents = null)
{
    private static bool ValidText(string? text, int max) => text is { Length: > 0 } && text.Length <= max &&
        text == text.Trim() && !text.Any(char.IsControl);

    internal void Validate()
    {
        if (!Confirmed || Action is not ("create" or "withdraw") ||
            CommandId == Guid.Empty || PositionId == Guid.Empty || OfferId == Guid.Empty ||
            (Action == "create") != (CommandId == OfferId) || LocationId == Guid.Empty || CatalogId == Guid.Empty ||
            CatalogRevision < 1 || ExpectedRevision is < 1 or int.MaxValue || ExpectedInspectionVersion < 0 ||
            ExpectedDraftVersion is < 0 or int.MaxValue || !ValidText(ConfirmedLocationCode, 48) || !ValidText(Reason, 240) ||
            UnitPriceMinor is < 1 or > 100_000_000 || Currency is not { Length: 3 } || Currency.Any(c => c is < 'A' or > 'Z'))
            throw new Fault(400, "invalid_finished_draft", "Check the finished item, its bin, the selling price and your confirmation.");
    }
}

internal sealed record FinishedDraftStatus(int Version, string Action, Guid OfferId, string Currency, int UnitPriceMinor)
{
    internal static FinishedDraftStatus? Read(NpgsqlDataReader r, int i) => r.IsDBNull(i) ? null :
        new(r.GetInt32(i), r.GetString(i + 1), r.GetGuid(i + 2), r.GetString(i + 3), r.GetInt32(i + 4));
}

internal sealed record FinishedDraftRow(Guid CommandId, Guid CorrelationId, int Version, string Action, Guid OfferId,
    int StockRevision, int InspectionVersion, Guid LocationId, string LocationCode, Guid CatalogId, int CatalogRevision,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents,
    string Currency, int UnitPriceMinor, string Reason, DateTime RecordedAt);

internal sealed record FinishedDraftHistory(Guid PositionId, Guid LocationId, int Revision, int InspectionVersion,
    int DraftVersion, List<FinishedDraftRow> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? NextBefore);

internal sealed class FinishedDrafts(NpgsqlDataSource db)
{
    private const string Kind = "finished-draft";
    internal const string Header = "X-BrickVault-Finished-Drafts";

    internal static void Require(HttpContext context)
    {
        if (context.Request.Headers[Header] != "1")
            throw new Fault(426, "finished_drafts_upgrade_required", "Update Workbench to review finished item draft offers.");
    }

    public async Task<Receipt> Save(FinishedDraftCommand command, Guid correlation, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        var receipt = new Receipt(command.CommandId, command.PositionId, command.ExpectedDraftVersion + 1, Kind, correlation);
        try
        {
            await using var save = Query(connection, tx, """
                INSERT INTO brickvault.finished_draft_events(command_id,position_id,version,action,offer_id,stock_revision,
                    inspection_version,location_id,location_code,catalog_id,catalog_revision,set_contents,currency,unit_price_minor,reason)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                """, command.CommandId, command.PositionId, receipt.Revision, command.Action, command.OfferId,
                command.ExpectedRevision, command.ExpectedInspectionVersion, command.LocationId, command.ConfirmedLocationCode,
                command.CatalogId, command.CatalogRevision, SetContents.Parameter(command.SetContents),
                command.Currency, command.UnitPriceMinor, command.Reason);
            await save.ExecuteNonQueryAsync(token);
            // A draft records the operator's decision only. No publication or allocation task is enqueued.
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_ownership_conflict")
        {
            throw LotOwnership.FinishedConflict();
        }
        catch (PostgresException ex) when (Transfers.Rejection(ex) is { } fault) { throw fault; }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_draft_stale" or "commands_kind_entity_id_revision_key")
        {
            throw new Fault(409, "revision_conflict", "Review the latest bin, inspection and draft history before continuing.");
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_draft_conflict")
        {
            throw new Fault(409, "finished_draft_conflict", "Review the active draft, the item's availability and its current catalog details.");
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_draft_invalid" or "finished_draft_label")
        {
            throw new Fault(409, "invalid_finished_draft", "Verify the bin label, exact item, contents and draft terms.");
        }
    }

    internal sealed record ActiveDraft(Guid Project, int Version, int Stock, int Inspection, string Currency,
        int Price, Guid Location, CatalogRow Catalog, SetContents? Contents, DateTime ChangedAt);

    // Reuse the same physical, identity and availability checks on every
    // read that depends on the currently active draft.
    internal static async Task<ActiveDraft> Active(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid positionId, Guid offerId, CancellationToken token, long? linkedInventoryId = null)
    {
        if (positionId == Guid.Empty || offerId == Guid.Empty) throw Fault.Invalid();
        var rows = await Rows(connection, tx, """
            SELECT u.project_id,d.version,o.revision,o.inspection_version,d.currency,d.unit_price_minor,
                   o.location_id,o.catalog,o.set_contents,
                   greatest(d.recorded_at,t.recorded_at,i.recorded_at,s.recorded_at,link.recorded_at)
            FROM brickvault.current_finished_drafts d
            JOIN brickvault.current_project_outputs o ON o.command_id=d.position_id
            JOIN brickvault.project_consumptions u ON u.command_id=o.command_id
            JOIN brickvault.catalog c ON c.id=o.catalog_id
            LEFT JOIN brickvault.current_finished_ownership link ON link.position_id=d.position_id
            LEFT JOIN brickvault.project_output_transfers t ON t.position_id=d.position_id AND t.revision=o.revision
            LEFT JOIN brickvault.project_output_inspections i ON i.position_id=d.position_id AND i.version=o.inspection_version
            LEFT JOIN brickvault.project_output_dispositions s ON s.command_id=o.disposition_id
            WHERE d.position_id=$1 AND d.offer_id=$2 AND d.active AND NOT o.review_required
              AND (o.disposition_state IS NULL OR o.disposition_state='available')
              -- A later catalog edit must not strand an existing link. Only the
              -- linked lot may be reviewed and retired against the frozen item.
              AND ((c.integration_eligible AND c.revision=o.catalog_revision)
                   OR (link.action='bind' AND link.offer_id=d.offer_id AND link.inventory_id=$3))
              AND NOT EXISTS (
                  SELECT FROM brickvault.location_registry_events e WHERE e.location_id=o.location_id AND e.kind='archived')
            """, r => new ActiveDraft(r.GetGuid(0), r.GetInt32(1), r.GetInt32(2), r.GetInt32(3), r.GetString(4),
                r.GetInt32(5), r.GetGuid(6), FinishedStock.Catalog(r, 7), SetContents.Read(r, 8), r.GetDateTime(9)),
            token, positionId, offerId, Nullable(NpgsqlDbType.Bigint, linkedInventoryId));
        if (rows.Count == 0)
            throw new Fault(409, "finished_draft_conflict", "Review the current draft, bin, catalog and inspection.");
        return rows.Single();
    }

    public async Task<FinishedDraftHistory> History(Guid positionId, int? before, CancellationToken token)
    {
        if (positionId == Guid.Empty || before is < 2) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var current = await Rows(connection, tx, """
            SELECT o.location_id,o.revision,o.inspection_version,coalesce(d.version,0)
            FROM brickvault.current_project_outputs o
            LEFT JOIN brickvault.current_finished_drafts d ON d.position_id=o.command_id
            WHERE o.command_id=$1
            """, r => (Location: r.GetGuid(0), Revision: r.GetInt32(1), Inspection: r.GetInt32(2), Draft: r.GetInt32(3)),
            token, positionId);
        if (current.Count == 0) throw new Fault(404, "unknown_finished_item", "This finished item could not be found.");
        var rows = await Rows(connection, tx, """
            SELECT d.command_id,c.correlation_id,d.version,d.action,d.offer_id,d.stock_revision,d.inspection_version,
                   d.location_id,d.location_code,d.catalog_id,d.catalog_revision,d.set_contents,d.currency,
                   d.unit_price_minor,d.reason,d.recorded_at
            FROM brickvault.finished_draft_events d JOIN brickvault.commands c USING(command_id)
            WHERE d.position_id=$1 AND ($2::integer IS NULL OR d.version<$2)
            ORDER BY d.version DESC LIMIT 26
            """, r => new FinishedDraftRow(r.GetGuid(0), r.GetGuid(1), r.GetInt32(2), r.GetString(3), r.GetGuid(4),
                r.GetInt32(5), r.GetInt32(6), r.GetGuid(7), r.GetString(8), r.GetGuid(9), r.GetInt32(10),
                SetContents.Read(r, 11), r.GetString(12), r.GetInt32(13), r.GetString(14), r.GetDateTime(15)),
            token, positionId, Nullable(NpgsqlDbType.Integer, before));
        int? next = null;
        if (rows.Count > 25)
        {
            rows.RemoveAt(25);
            next = rows[^1].Version;
        }
        var item = current.Single();
        return new(positionId, item.Location, item.Revision, item.Inspection, item.Draft, rows, next);
    }
}
