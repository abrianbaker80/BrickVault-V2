using System.Data;
using System.Globalization;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedLotOwner(Guid OfferId, DateTime EffectiveAt, DateTime? RetiredAt);
internal sealed record FinishedDraftComparison(string Source, DateTime AsOf, Guid PositionId, Guid ProjectId,
    Guid OfferId, int DraftVersion, int StockRevision, int InspectionVersion, Guid LocationId, Guid CatalogId,
    int CatalogRevision, SetContents? SetContents, string Currency, int UnitPriceMinor, string InventoryId,
    InventorySweepSummary? Attempt, ObservedInventoryLot? Lot, IReadOnlyList<FinishedLotOwner> Owners,
    IReadOnlyList<string> Issues);

internal sealed partial class LotOwnership
{
    internal async Task<FinishedDraftComparison> CompareFinished(Guid positionId, Guid offerId, string inventoryId,
        CancellationToken token, bool ownershipSupported)
    {
        if (!OrderRevisions.ParseOrderId(inventoryId, out var id))
            throw new Fault(400, "invalid_inventory_id", "Enter the simulator listing’s positive inventory ID.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var draft = await FinishedDrafts.Active(connection, tx, positionId, offerId, token, id);
        var attempt = await InventoryObservations.SelectAttempt(connection, tx, null, token);
        var history = await Rows(connection, tx, """
            SELECT offer_id,effective_at,retired_at,position_id FROM brickvault.sim_listing_ownership
            WHERE inventory_id=$1 ORDER BY effective_at DESC,id
            """, r => (Owner: new FinishedLotOwner(r.GetGuid(0), r.GetDateTime(1), Optional<DateTime>(r, 2)),
                Finished: !r.IsDBNull(3)), token, id);
        var owners = history.Select(row => row.Owner).ToArray();

        // A missing stockroom read cannot prove absence. Never fall back to
        // earlier data or compare a sweep that began before the last local change.
        ObservedInventoryLot? lot = null;
        var issues = new List<string>();
        if (attempt is null) issues.Add("no_sweep");
        else if (attempt.Status != "complete") issues.Add("incomplete_sweep");
        else if (attempt.StartedAt <= draft.ChangedAt) issues.Add("sweep_predates_item");
        else
        {
            lot = (await Rows(connection, tx, """
                SELECT inventory_id::text,scope,item_number,item_type,condition,completeness,color_id,quantity,
                       description,stock_room_id,unit_price
                FROM brickvault.sim_inventory_lots WHERE sweep_id=$1 AND inventory_id=$2
                """, r => ObservedInventoryLot.Read(r, 0), token, attempt.Id, id)).SingleOrDefault();
            if (lot is null) issues.Add("lot_not_observed");
        }

        // Opening listings remain tied to their original stock even when the bin is empty.
        await using var opening = Query(connection, tx,
            "SELECT 1 FROM brickvault.opening_stock_scopes WHERE listing=$1 LIMIT 1", inventoryId);
        if (await opening.ExecuteScalarAsync(token) is not null) issues.Add("opening_stock_listing");
        if (owners.Any(o => o.RetiredAt is null)) issues.Add("lot_already_bound");
        if (owners.Any(o => o.OfferId != offerId)) issues.Add("lot_has_other_owner");
        await using var another = Query(connection, tx, """
            SELECT 1 FROM brickvault.current_finished_ownership WHERE offer_id=$1 AND inventory_id<>$2 AND action='bind'
            """, offerId, id);
        if (await another.ExecuteScalarAsync(token) is not null) issues.Add("offer_already_bound");
        await using var buyer = Query(connection, tx, "SELECT brickvault.finished_buyer_review($1)", id);
        if (await buyer.ExecuteScalarAsync(token) is true) issues.Add("buyer_review_required");
        if (!ownershipSupported && (history.Any(row => row.Finished) ||
            issues.Contains("offer_already_bound") || issues.Contains("buyer_review_required")))
            throw new Fault(426, "finished_ownership_upgrade_required", "Update Workbench to review finished listing ownership.");
        if (draft.Currency != "USD") issues.Add("price_currency_unverified");
        if (lot is not null) issues.AddRange(FinishedDifferences(draft.Catalog, draft.Currency, draft.Price, lot));

        // No binding token. Even identical fields cannot identify a particular
        // physical unit, and the inventory feed does not prove set contents.
        return new(Source, asOf, positionId, draft.Project, offerId, draft.Version, draft.Stock, draft.Inspection,
            draft.Location, draft.Catalog.Id, draft.Catalog.Revision, draft.Contents, draft.Currency, draft.Price,
            DecimalId(id), attempt, lot, owners, issues);
    }

    internal static IEnumerable<string> FinishedDifferences(CatalogRow catalog, string currency, int priceMinor,
        ObservedInventoryLot lot)
    {
        if (!LotOwnershipRules.SameVariant(lot, catalog)) yield return "catalog_identity_mismatch";
        if (catalog.ItemType == "set") yield return "set_contents_unverified";
        if (!string.IsNullOrWhiteSpace(lot.Description)) yield return "description_review_required";
        if (lot.IsStockRoom) yield return "stockroom_only";
        if (lot.Quantity != 1) yield return "quantity_mismatch";
        if (lot.UnitPrice is null) yield return "observed_price_unknown";
        else if (currency == "USD" && OrderSnapshot.AmountValue(lot.UnitPrice) !=
            OrderSnapshot.AmountValue((priceMinor / 100m).ToString("0.00", CultureInfo.InvariantCulture)))
            yield return "unit_price_mismatch";
    }
}
