using System.Data;
using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OfferTargetSource(Guid PurchaseId, int PurchaseRevision, int BackedQuantity,
    IReadOnlyList<BackingRow> Backing);

internal sealed record OfferTargetPreview(string Scope, DateTime AsOf, Guid WorkspaceId, Guid OfferId,
    Guid OriginPurchaseId, Guid CatalogId, int CatalogRevision, int CurrentCatalogRevision, string Currency,
    int UnitPriceMinor, bool PriceVerified, SetContents? SetContents, string Destination, int RequestedQuantity,
    int TotalBackedQuantity, IReadOnlyList<OfferTargetSource> Sources, IReadOnlyList<string> Reasons,
    int? PublicQuantity, int? StockroomQuantity, int? WithheldQuantity,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)] string? BuyerDescription = null)
{
    // No market observations or bindings exist in this internal-only workflow.
    public int? ObservedQuantity => null;
}

internal sealed class OfferTargetPreviews(NpgsqlDataSource db)
{
    private sealed record Offer(DateTime AsOf, Guid Origin, Guid Catalog, int Revision, int CurrentRevision,
        bool Eligible, bool IsSet, string Currency, int Price, bool PriceVerified, SetContents? Contents, bool IsDraft, string? BuyerDescription);
    private sealed record Position(Guid Purchase, BackingRow Backing, bool Shortage, bool Consistent, SetContents? Contents);

    internal Task<OfferTargetPreview> Get(Guid offerId, HttpContext context, CancellationToken token)
    {
        var session = (Session)context.Items[typeof(Session)]!;
        session.RequireWorkspace(context.Request.Headers);
        var query = context.Request.Query;
        var destination = query["destination"];
        var quantity = query["quantity"];
        if (destination.Count != 1 || destination[0] is not ("public" or "stockroom") ||
            quantity.Count != 1 || quantity[0] is not { Length: > 0 } amount || !amount.All(char.IsAsciiDigit) ||
            !int.TryParse(amount, NumberStyles.None, CultureInfo.InvariantCulture, out var units))
            throw new Fault(400, "invalid_offer_target", "Choose public or stockroom and a nonnegative whole quantity.");
        return Read(offerId, session.WorkspaceId, destination[0]!, units, token);
    }

    internal async Task<OfferTargetPreview> Read(Guid offerId, Guid workspaceId, string destination, int quantity,
        CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await using (var mode = Query(connection, tx, "SET TRANSACTION READ ONLY"))
            await mode.ExecuteNonQueryAsync(token);
        await Migration.CheckWithin(connection, tx, token);

        var offer = (await Rows(connection, tx, """
            SELECT transaction_timestamp(),o.purchase_id,o.catalog_id,o.catalog_revision,c.revision,c.integration_eligible,
                c.item_type='set',o.currency,o.unit_price_minor,o.price_scale_verified,o.set_contents,d.id IS NOT NULL,o.buyer_description
            FROM brickvault.offers o JOIN brickvault.catalog c ON c.id=o.catalog_id
            LEFT JOIN brickvault.internal_draft_offers d ON d.id=o.id WHERE o.id=$1
            """, r => new Offer(r.GetDateTime(0), r.GetGuid(1), r.GetGuid(2), r.GetInt32(3), r.GetInt32(4),
                r.GetBoolean(5), r.GetBoolean(6), r.GetString(7), r.GetInt32(8),
                OfferPriceScale.CanInterpret(r.GetString(7), r.GetBoolean(9)), SetContents.Read(r,10),
                r.GetBoolean(11), r["buyer_description"] as string), token, offerId)).SingleOrDefault() ??
            throw new Fault(404, "unknown_offer", "No offer has that identifier.");

        // Historical membership survives a full withdrawal, even though it no longer supplies units.
        var purchases = await Rows(connection, tx, """
            SELECT p.id,p.revision FROM (
                SELECT b.purchase_id FROM brickvault.offer_backing b WHERE b.offer_id=$1
                UNION SELECT $2::uuid
            ) member JOIN brickvault.purchases p ON p.id=member.purchase_id
            ORDER BY p.id
            """, r => (Id:r.GetGuid(0), Revision:r.GetInt32(1)), token, offerId, offer.Origin);
        var positions = await Rows(connection, tx, """
            SELECT p.purchase_id,b.placement_id,b.quantity,
                EXISTS (SELECT 1 FROM brickvault.stock_shortage_cases s WHERE s.position_id=b.placement_id
                    AND s.resolved_by_command_id IS NULL),
                p.catalog_id=$2 AND p.catalog_revision=$3 AND p.quantity >=
                    (SELECT sum(other.quantity) FROM brickvault.current_offer_backing other
                        WHERE other.placement_id=b.placement_id)
                    + COALESCE((SELECT sum(h.remaining_quantity) FROM brickvault.current_build_holds h
                        WHERE h.position_id=b.placement_id),0)
                    + COALESCE((SELECT buyer.quantity FROM brickvault.current_buyer_reservation_totals buyer
                        WHERE buyer.position_id=b.placement_id),0)
                    + COALESCE((SELECT q.quantity FROM brickvault.current_position_quarantine q
                        WHERE q.position_id=b.placement_id),0),
                sc.set_contents
            FROM brickvault.current_offer_backing b JOIN brickvault.current_placement_stock p ON p.id=b.placement_id
            LEFT JOIN brickvault.position_set_contents sc ON sc.position_id=b.placement_id
            WHERE b.offer_id=$1 ORDER BY p.purchase_id,b.placement_id
            """, r => new Position(r.GetGuid(0), new(r.GetGuid(1), r.GetInt32(2)), r.GetBoolean(3), r.GetBoolean(4),
                SetContents.Read(r,5)), token, offerId, offer.Catalog, offer.Revision);
        var byPurchase = positions.ToLookup(p => p.Purchase, p => p.Backing);
        var sources = purchases.Select(p =>
        {
            var lines = byPurchase[p.Id].ToList();
            return new OfferTargetSource(p.Id, p.Revision, lines.Sum(b => b.Quantity), lines);
        }).ToList();
        if (positions.Any(p => p.Backing.Quantity < 1) || sources.Sum(s => s.Backing.Count) != positions.Count)
            throw new Fault(409, "offer_backing_unverified", "The offer's recorded stock cannot be reconciled.");
        var total = sources.Sum(s => s.BackedQuantity);
        var reasons = new List<string>();
        if (!offer.IsDraft) reasons.Add("unverified_offer_origin");
        if (offer.CurrentRevision != offer.Revision) reasons.Add("catalog_changed");
        if (!offer.Eligible) reasons.Add("catalog_ineligible");
        if (offer.IsSet && (offer.Contents is null || positions.Any(p => p.Contents is null)))
            reasons.Add("set_contents_unverified");
        if ((!offer.IsSet && (offer.Contents is not null || positions.Any(p => p.Contents is not null))) ||
            (offer.Contents is not null && positions.Any(p => p.Contents is not null && p.Contents != offer.Contents)))
            reasons.Add("set_contents_mismatch");
        if (!offer.PriceVerified) reasons.Add("price_unverified");
        if (positions.Any(p => p.Shortage)) reasons.Add("stock_shortage_open");
        if (positions.Any(p => !p.Consistent)) reasons.Add("backing_inconsistent");
        if (quantity > total) reasons.Add("quantity_exceeds_backing");
        bool blocked = quantity > 0 && reasons.Count > 0;
        return new("offer-target-preview", offer.AsOf, workspaceId, offerId, offer.Origin, offer.Catalog,
            offer.Revision, offer.CurrentRevision, offer.Currency, offer.Price, offer.PriceVerified, offer.Contents,
            destination, quantity, total, sources, reasons, blocked ? null : destination == "public" ? quantity : 0,
            blocked ? null : destination == "stockroom" ? quantity : 0, blocked ? null : total - quantity, offer.BuyerDescription);
    }
}
