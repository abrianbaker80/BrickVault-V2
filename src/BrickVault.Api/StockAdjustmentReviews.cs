using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed class StockAdjustmentReviews(NpgsqlDataSource db)
{
    public async Task<StockAdjustmentReview> Read(Guid locationId, Guid positionId, Guid caseId, string? after,
        int limit, CancellationToken token, bool quarantine = false, bool draftEligibility = false, bool projectCustody = false)
    {
        if (limit is < 1 or > 100)
            throw new Fault(400, "invalid_adjustment_page", "Choose an offer page size from 1 to 100.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await using (var mode = Query(connection, tx, "SET TRANSACTION READ ONLY"))
            await mode.ExecuteNonQueryAsync(token);
        await Migration.CheckWithin(connection, tx, token);

        var rows = await Rows(connection, tx, """
            SELECT transaction_timestamp(),l.id,l.revision,l.code,l.name,p.purchase_id,buy.revision,p.quantity,
                d.id,d.reference,d.quantity,d.item_cost_minor,buy.currency,p.origin_placement_id,p.catalog_id,p.catalog_revision,
                sc.id, COALESCE((SELECT sum(h.remaining_quantity) FROM brickvault.current_build_holds h
                    WHERE h.position_id=p.id),0)::integer,
                offers.backed,offers.entries,
                COALESCE((SELECT q.quantity FROM brickvault.current_position_quarantine q WHERE q.position_id=p.id),0),
                offers.has_protected_backing, COALESCE((SELECT quantity FROM brickvault.current_buyer_reservation_totals WHERE position_id=p.id),0)
            FROM brickvault.current_placement_stock p
            JOIN brickvault.locations l ON l.id=p.location_id
            JOIN brickvault.purchases buy ON buy.id=p.purchase_id
            JOIN brickvault.deliveries d ON d.id=p.delivery_id
            LEFT JOIN brickvault.stock_shortage_cases sc
                ON sc.position_id=p.id AND sc.id=$3 AND sc.resolved_by_command_id IS NULL
            CROSS JOIN LATERAL (
                SELECT COALESCE(sum(b.quantity),0)::integer AS backed,count(*)::integer AS entries,
                    COALESCE(bool_or(draft.id IS NULL),false) AS has_protected_backing
                FROM brickvault.current_offer_backing b LEFT JOIN brickvault.internal_draft_offers draft ON draft.id=b.offer_id
                WHERE b.placement_id=p.id
            ) offers
            WHERE p.id=$1 AND p.location_id=$2
            """, r => (AsOf: r.GetDateTime(0), Location: new LocationRow(r.GetGuid(1), r.GetInt32(2), r.GetString(3), r.GetString(4)),
                Purchase: r.GetGuid(5), Revision: r.GetInt32(6), Ledger: r.GetInt32(7),
                Receipt: new AdjustmentReceiptEvidence(r.GetGuid(8), r.GetString(9), r.GetInt32(10), Optional<decimal>(r, 11),
                    r.GetString(12), r.GetGuid(13), r.GetGuid(14), r.GetInt32(15)),
                Case: Optional<Guid>(r, 16), Protected: r.GetInt32(17), Backed: r.GetInt32(18), OfferCount: r.GetInt32(19),
                Quarantined: r.GetInt32(20), HasProtectedBacking: r.GetBoolean(21), Buyer: r.GetInt32(22)),
            token, positionId, locationId, caseId);
        if (rows.Count == 0)
            throw new Fault(404, "unknown_adjustment_position", "No receipt position with that identifier belongs to this bin.");
        var position = rows.Single();
        if (position.Case is null)
            throw new Fault(404, "unknown_open_shortage", "No open shortage with that identifier belongs to this receipt position.");

        var latest = (await Rows(connection, tx, StockCounts.ObservationProjection + "\n" + """
            WHERE n.position_id=$1
            ORDER BY n.expected_purchase_revision DESC LIMIT 1
            """, StockCounts.ReadObservation, token, positionId)).Single();
        if (latest.LedgerQuantity != position.Ledger)
            throw new Fault(409, "stock_recount_required", "Stock changed after the latest witness. Record a fresh count for this receipt position before reviewing a loss.");
        if (!quarantine && position.Quarantined > 0) throw StockQuarantines.Upgrade();
        // A retained client uses whole-position totals for its loss form, across all offer pages.
        if (!draftEligibility && position.HasProtectedBacking)
            throw new Fault(426, "draft_reduction_client_upgrade_required", "Update Workbench to review offers protected from draft reductions.");

        var cursor = await CheckCursor(connection, tx, caseId, positionId, position.Revision, after, token);
        var offers = await Rows(connection, tx, """
            SELECT o.id,b.quantity,o.unit_price_minor,o.currency,draft.id IS NOT NULL,o.price_scale_verified
            FROM brickvault.current_offer_backing b JOIN brickvault.offers o ON o.id=b.offer_id
            LEFT JOIN brickvault.internal_draft_offers draft ON draft.id=o.id
            WHERE b.placement_id=$1 AND ($2::uuid IS NULL OR o.id>$2)
            ORDER BY o.id LIMIT $3
            """, r => new AdjustmentOfferBacking(r.GetGuid(0), r.GetInt32(1), r.GetInt32(2), r.GetString(3),
                draftEligibility ? r.GetBoolean(4) : null, OfferPriceScale.Verified(r.GetString(3), r.GetBoolean(5))),
            token, positionId, Nullable(NpgsqlDbType.Uuid, cursor), limit + 1);
        string? next = null;
        if (offers.Count > limit)
        {
            offers.RemoveAt(limit);
            next = FormattableString.Invariant($"v1.{caseId:N}.{positionId:N}.{position.Revision}.{offers[^1].Id:N}");
        }

        AdjustmentProjectCustody? checkout = null;
        if (projectCustody && position.Protected > 0)
        {
            // Checkout creates one position whose transfer ID identifies its replacement hold.
            checkout = (await Rows(connection, tx, """
                SELECT h.id,x.project_id,plan.revision,plan.name,h.remaining_quantity
                FROM brickvault.project_custody x
                JOIN brickvault.current_build_holds h ON h.id=x.replacement_hold_id AND h.position_id=x.transfer_id
                CROSS JOIN LATERAL (
                    SELECT revision,name FROM brickvault.build_project_revisions
                    WHERE project_id=x.project_id ORDER BY revision DESC LIMIT 1
                ) plan
                WHERE x.transfer_id=$1 AND h.remaining_quantity>0
                """, r => new AdjustmentProjectCustody(r.GetGuid(0), r.GetGuid(1), r.GetInt32(2), r.GetString(3), r.GetInt32(4)),
                token, positionId)).SingleOrDefault();
        }

        var loss = Math.Max(0, position.Ledger - latest.CountedQuantity);
        var afterLoss = position.Ledger - loss;
        var hasQuarantine = position.Quarantined > 0;
        // An aggregate shortage cannot show how many quarantined units would remain after posting.
        int? capacity = hasQuarantine && loss > 0 ? null :
            Math.Max(0, afterLoss - position.Protected - position.Buyer - position.Quarantined);
        int? minimumReduction = capacity is int knownCapacity ? Math.Max(0, position.Backed - knownCapacity) : null;
        return new StockAdjustmentReview("stock-adjustment-review", position.AsOf, true, position.Location,
            positionId, caseId, position.Purchase, position.Revision, position.Receipt, latest, position.Ledger,
            loss, afterLoss, position.Protected, Math.Max(0, position.Protected - afterLoss), position.Backed,
            position.OfferCount, capacity, minimumReduction, offers, next,
            quarantine ? position.Quarantined : null, quarantine ? hasQuarantine : null, BuyerStockProjection.Positive(position.Buyer), checkout);
    }

    private static async Task<Guid?> CheckCursor(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid caseId, Guid positionId, int revision, string? after, CancellationToken token)
    {
        if (after is null) return null;
        if (after.Length > 112) throw InvalidCursor();
        var parts = after.Split('.');
        if (parts.Length != 5 || parts[0] != "v1" ||
            !Guid.TryParseExact(parts[1], "N", out var cursorCase) || cursorCase != caseId ||
            !Guid.TryParseExact(parts[2], "N", out var cursorPosition) || cursorPosition != positionId ||
            !int.TryParse(parts[3], NumberStyles.None, CultureInfo.InvariantCulture, out var cursorRevision) ||
            !Guid.TryParseExact(parts[4], "N", out var offerId))
            throw InvalidCursor();
        if (cursorRevision != revision)
            throw new Fault(409, "stale_adjustment_page", "This purchase has changed. Reload the review from its first offer page.");
        await using var membership = Query(connection, tx, """
            SELECT 1 FROM brickvault.current_offer_backing WHERE placement_id=$1 AND offer_id=$2
            """, positionId, offerId);
        if (await membership.ExecuteScalarAsync(token) is null) throw InvalidCursor();
        return offerId;
    }

    private static Fault InvalidCursor() =>
        new(400, "invalid_adjustment_cursor", "Use the next cursor from this receipt position and open shortage.");
}
