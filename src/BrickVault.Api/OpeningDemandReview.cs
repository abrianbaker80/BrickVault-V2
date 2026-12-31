using System.Globalization;
using System.Text.Json;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// This comparison has no role in allocation, pick readiness or dispatch.
// Keep the claims, accepted order lines and physical positions independent:
// the same listing may have several of each.
internal static class OpeningDemandReviews
{
    private sealed record Origin(string Listing, Guid RunId, Guid PositionId, string ItemNumber, int ColorId,
        string Condition, bool Current, bool Archived, bool Moved);
    private sealed record Claim(string Listing, Guid RunId, Guid PositionId, Guid Id, Guid SourceOrder,
        long? OrderId, int Reserved, int InBin, int Shipped, bool Balanced,
        bool PriorAttempt, bool Matched, string? UnitPrice, int? Ordered);
    private sealed record Request(string Listing, long OrderId, int? Revision, string? Status, bool Pickup,
        bool Stale, bool Trusted, bool Mixed, bool PriorCustody, bool IdentityChanged, bool TermsChanged,
        int? FirstQuantity, OrderRevisionLine? Line);

    internal static async Task<IReadOnlyList<OpeningDemandReview>> Read(NpgsqlConnection c, NpgsqlTransaction tx,
        OrderRevision? revision, IReadOnlyList<OpeningReservation> reservations, CancellationToken token)
    {
        var candidates = reservations.Select(x => x.InventoryId)
            .Union((revision?.Lines ?? []).Select(x => x.InventoryId)).ToArray();
        if (candidates.Length == 0) return [];
        var origins = await Rows(c, tx, """
            SELECT s.listing,s.run_id,s.position_id,s.item_number,s.color_id,s.condition_code,
                   EXISTS (SELECT FROM brickvault.catalog c WHERE c.id=s.catalog_id AND c.revision=s.catalog_revision
                           AND c.integration_eligible) AND NOT EXISTS (
                       SELECT FROM brickvault.placement_positions p WHERE p.id=s.position_id),
                   EXISTS (SELECT FROM brickvault.location_registry_events e WHERE e.location_id=s.location_id AND e.kind='archived'),
                   EXISTS (SELECT FROM brickvault.opening_pick_history h WHERE (h.run_id,h.position_id)=(s.run_id,s.position_id))
            FROM brickvault.opening_stock_scopes s WHERE s.listing=ANY($1::text[])
            ORDER BY s.listing COLLATE "C",s.position_id
            """, r => new Origin(r.GetString(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),r.GetInt32(4),r.GetString(5),
                r.GetBoolean(6),r.GetBoolean(7),r.GetBoolean(8)), token, (object)candidates);
        if (origins.Count == 0) return [];
        var listings = origins.Select(x => x.Listing).Distinct().ToArray();
        var claims = await Rows(c, tx, """
            SELECT listing,run_id,position_id,claim_id,order_id,order_number,reserved,in_bin,shipped,
                   reserved=in_bin::bigint+loose+packed AND least(in_bin,loose,packed,shipped)>=0,
                   p.prior_attempt IS TRUE,p.matched IS TRUE,p.unit_price::text,p.ordered
            FROM brickvault.opening_pack_sources
            LEFT JOIN brickvault.opening_demand_proof p USING (run_id,claim_id,position_id,order_id)
            WHERE listing=ANY($1::text[])
            UNION ALL
            -- Supplemental reservations protect a later buyer. Preserve their
            -- original price and quantity even when the current line is gone.
            SELECT v.listing,v.run_id,v.position_id,v.id,v.id,v.remote_order::text,v.quantity,v.quantity,0,
                   true,false,(r.evidence#>>'{lines,0,inventoryId}'=v.listing AND
                       r.evidence#>>'{lines,0,quantity}'=v.quantity::text) IS TRUE,
                   r.evidence#>>'{lines,0,unitPrice}',v.quantity
            FROM brickvault.opening_reservations v
            LEFT JOIN brickvault.sim_order_revisions r ON (r.order_id,r.revision)=(v.remote_order,v.order_revision)
            WHERE v.listing=ANY($1::text[])
            """, r => new Claim(r.GetString(0),r.GetGuid(1),r.GetGuid(2),r.GetGuid(3),r.GetGuid(4),
                !r.IsDBNull(5) && OrderRevisions.ParseOrderId(r.GetString(5),out var number) ? number : null,
                r.GetInt32(6),r.GetInt32(7),r.GetInt32(8),r.GetBoolean(9),r.GetBoolean(10),r.GetBoolean(11),
                r.IsDBNull(12) ? null : r.GetString(12),Optional<int>(r,13)), token, (object)listings);
        var requests = await Requests(c, tx, listings, claims, token);

        // A complete latest sweep may corroborate the buyer-visible terms.
        // Its quantity never enters the physical comparison.
        var observed = await Rows(c, tx, """
            WITH latest AS (SELECT id FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 1)
            SELECT l.inventory_id::text,l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,
                   l.quantity,l.description,l.stock_room_id,l.unit_price
            FROM latest w
            JOIN brickvault.sim_inventory_scopes y ON y.sweep_id=w.id AND y.scope='Y' AND y.status='read'
            JOIN brickvault.sim_inventory_scopes s ON s.sweep_id=w.id AND s.scope='S' AND s.status='read'
            JOIN brickvault.sim_inventory_lots l ON l.sweep_id=w.id AND l.inventory_id::text=ANY($1::text[])
            """, r => ObservedInventoryLot.Read(r, 0), token, (object)listings);

        var selected = listings.ToHashSet();
        List<FinancialOpeningPosition> positions = [];
        try
        {
            await foreach (var value in OpeningValuation.Read(c, tx, token))
                if (selected.Contains(value.Position.InventoryId)) positions.Add(value.Position);
        }
        catch (Fault e) when (e.Code == "opening_valuation_incomplete")
        {
            // Never display a partial set of reconciled positions.
            positions.Clear();
        }
        var roster = origins.ToLookup(o => o.Listing);
        var lots = observed.ToDictionary(l => l.InventoryId);
        var stock = positions.ToLookup(p => p.InventoryId);
        var protectedUnits = claims.ToLookup(x => x.Listing);
        var orders = requests.ToLookup(x => x.Listing);
        return listings.Select(id => Compare(id, roster[id], lots.GetValueOrDefault(id), stock[id],
            protectedUnits[id], orders[id])).ToList();
    }

    private static async Task<List<Request>> Requests(NpgsqlConnection c, NpgsqlTransaction tx, string[] listings,
        List<Claim> claims, CancellationToken token)
    {
        // Include original orders even if the latest line disappeared. An
        // unallocated or untrusted revision must not disappear from demand.
        var original = claims.Where(x => x.OrderId.HasValue).Select(x => (Order: x.OrderId!.Value,x.Listing)).Distinct().ToArray();
        return await Rows(c, tx, """
            WITH latest AS MATERIALIZED (
                SELECT DISTINCT ON (order_id) order_id,revision,evidence,unique_count
                FROM brickvault.sim_order_revisions ORDER BY order_id,revision DESC
            ), consumers AS MATERIALIZED (
                SELECT r.order_id,line->>'inventoryId' AS listing FROM latest r
                CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line
                WHERE line->>'inventoryId'=ANY($1::text[])
                UNION
                SELECT * FROM unnest($2::bigint[],$3::text[])
            )
            SELECT i.listing,i.order_id,r.revision,q.provider_status,coalesce(q.pickup,false),
                   coalesce(a.status IN ('stale','pending','deferred') OR a.revision<>r.revision,false)
                   OR EXISTS (SELECT FROM brickvault.sim_order_collection_hints h
                              WHERE h.order_id=i.order_id AND h.recorded_at>a.started_at),
                   (q.contents_trusted AND q.allocated AND NOT q.restock_review AND q.work_action='review-line'
                    AND a.status IN ('accepted','unchanged') AND a.revision=r.revision AND q.revision=r.revision
                    AND d.state='review' AND d.reason IN ('no_historical_binding','amendment_time_unverified')
                    AND d.revision=r.revision AND d.binding_id IS NULL AND d.protected_quantity=0
                    AND d.required_quantity::text=line->>'quantity' AND q.total_count=d.required_quantity
                    AND NOT EXISTS (SELECT FROM brickvault.sim_lot_bindings b WHERE b.inventory_id=d.inventory_id)) IS TRUE,
                   coalesce(r.unique_count>1 OR past.mixed,false),
                   EXISTS (SELECT FROM brickvault.fulfillment_events e WHERE e.order_id=i.order_id)
                   OR EXISTS (SELECT FROM brickvault.opening_pick_history h WHERE h.remote_order=i.order_id),
                   coalesce(past.identity_changed,false),
                   (lower(q.payment_status)='received' AND nullif(btrim(q.shipping_method),'') IS NOT NULL
                    AND q.address_state IN ('original','approved') AND NOT coalesce(past.terms_changed,false)
                    AND line->>'currencyCode'=r.evidence#>>'{cost,currencyCode}'
                    AND line->>'currencyCode'=q.terms->>'paymentCurrency'
                    AND (line->>'unitPrice')::numeric*(line->>'quantity')::integer=
                        (r.evidence#>>'{cost,subtotal}')::numeric) IS NOT TRUE,
                   past.first_quantity,line
            FROM consumers i
            LEFT JOIN latest r ON r.order_id=i.order_id
            LEFT JOIN brickvault.fulfillment_work_queue q ON q.order_id=i.order_id
            LEFT JOIN brickvault.current_customer_demands d ON d.order_id=i.order_id AND d.inventory_id::text=i.listing
            LEFT JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=i.listing
            LEFT JOIN LATERAL (
                SELECT req.started_at,coalesce(a.status,'pending') AS status,a.revision
                FROM brickvault.sim_order_read_requests req
                LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
                WHERE req.order_id=i.order_id ORDER BY req.sequence_no DESC LIMIT 1
            ) a ON true
            LEFT JOIN LATERAL (
                SELECT min((old->>'quantity')::integer) FILTER (WHERE v.revision=1) AS first_quantity,
                       bool_or(v.unique_count>1) AS mixed,
                       bool_or((old->>'inventoryId',old->>'itemType',old->>'itemNumber',old->>'condition',old->>'colorId',old->>'completeness')
                           IS DISTINCT FROM (i.listing,line->>'itemType',line->>'itemNumber',line->>'condition',line->>'colorId',line->>'completeness')) AS identity_changed,
                       bool_or(v.status<>'PAID' OR t.terms IS DISTINCT FROM q.terms
                           OR (v.evidence->>'dateOrdered',old->>'description',old->>'currencyCode',(old->>'unitPrice')::numeric)
                           IS DISTINCT FROM (r.evidence->>'dateOrdered',line->>'description',line->>'currencyCode',(line->>'unitPrice')::numeric)
                           OR v.evidence#>>'{cost,currencyCode}' IS DISTINCT FROM old->>'currencyCode'
                           OR (v.evidence#>>'{cost,subtotal}')::numeric IS DISTINCT FROM
                               (old->>'unitPrice')::numeric*(old->>'quantity')::integer) AS terms_changed
                FROM brickvault.sim_order_revisions v
                LEFT JOIN brickvault.fulfillment_order_terms t USING(order_id,revision)
                LEFT JOIN LATERAL jsonb_array_elements(v.evidence->'lines') old ON old->>'inventoryId'=i.listing
                WHERE v.order_id=i.order_id AND v.revision<r.revision
            ) past ON true
            ORDER BY i.order_id
            """, r => new Request(r.GetString(0),r.GetInt64(1),Optional<int>(r,2),r.IsDBNull(3) ? null : r.GetString(3),
                r.GetBoolean(4),r.GetBoolean(5),r.GetBoolean(6),r.GetBoolean(7),r.GetBoolean(8),r.GetBoolean(9),r.GetBoolean(10),
                Optional<int>(r,11),r.IsDBNull(12) ? null : JsonSerializer.Deserialize<OrderRevisionLine>(r.GetString(12),Wire.Json)),
            token, (object)listings, original.Select(x => x.Order).ToArray(), original.Select(x => x.Listing).ToArray());
    }

    private static OpeningDemandReview Compare(string listing, IEnumerable<Origin> origins, ObservedInventoryLot? lot,
        IEnumerable<FinancialOpeningPosition> stock, IEnumerable<Claim> claims, IEnumerable<Request> requests)
    {
        var roster = origins.ToDictionary(x => (x.RunId,x.PositionId));
        var first = origins.First();
        var byPosition = claims.ToLookup(x => (x.RunId,x.PositionId));
        var byOrder = claims.ToLookup(x => x.OrderId);
        HashSet<string> blockers = [];
        if (lot is not { Scope:"Y", UnitPrice:not null }) blockers.Add("untrusted-listing");
        if (lot is not null && (lot.ItemType != "PART" || lot.Completeness is not null ||
            (lot.ItemNumber,lot.ColorId,lot.Condition) != (first.ItemNumber,first.ColorId,first.Condition)))
            blockers.Add("identity-changed");
        if (claims.Any(x => x.OrderId is null || !roster.ContainsKey((x.RunId,x.PositionId))) ||
            claims.GroupBy(x => x.Id).Any(g => g.Count() != 1)) blockers.Add("claims-incomplete");

        List<OpeningDemandPosition> positions = [];
        foreach (var p in stock)
        {
            var key = (p.RunId,p.PositionId);
            var rows = byPosition[key];
            var source = roster[key];
            List<string> issues = [];
            if (!source.Current || (p.ItemNumber,p.ColorId,p.Condition) != (first.ItemNumber,first.ColorId,first.Condition))
                issues.Add("identity-changed");
            if (source.Archived) issues.Add("archived-bin");
            if (p.CountShortageOpen) issues.Add("count-shortage");
            if (source.Moved || p.ShippedQuantity > 0 || p.BinQuantity != p.OpenQuantity) issues.Add("prior-custody");
            if (rows.Any(x => !x.Balanced) || rows.Sum(x => (long)x.Reserved) != p.CustomerQuantity ||
                rows.Sum(x => (long)x.InBin) != p.ReservedInBin || rows.Sum(x => (long)x.Shipped) != p.ShippedQuantity)
                issues.Add("claims-incomplete");
            positions.Add(new(p.PositionId,p.LocationId,p.BinCode,p.BinQuantity,p.ReservedInBin,
                p.BuildQuantity-p.CheckedOut,p.UnclaimedQuantity,issues));
            blockers.UnionWith(issues);
        }
        if (positions.Count != roster.Count) blockers.Add("valuation-incomplete");

        List<OpeningDemandOrder> orders = [];
        foreach (var r in requests)
        {
            var rows = byOrder[r.OrderId];
            var reserved = rows.Sum(x => (long)x.Reserved);
            var original = reserved + rows.Sum(x => (long)x.Shipped);
            var line = r.Line;
            List<string> issues = [];
            if (r.Status is "CANCELLED" or "CANCELED") issues.Add("cancelled");
            if (r.Pickup) issues.Add("pickup");
            if (r.Stale) issues.Add("stale-order");
            if (r.Mixed) issues.Add("mixed-order");
            if (r.PriorCustody || rows.Any(x => x.PriorAttempt)) issues.Add("prior-custody");
            if (r.IdentityChanged || (r.Revision.HasValue && (line is null || line.ItemType != "PART" ||
                line.Completeness is not null || (line.ItemNumber,line.ColorId,line.Condition) !=
                    (first.ItemNumber,first.ColorId,first.Condition))))
                issues.Add("identity-changed");
            if (line is not null && ((!r.Mixed && r.TermsChanged) ||
                rows.Any(x => OrderSnapshot.AmountValue(x.UnitPrice) != OrderSnapshot.AmountValue(line.UnitPrice)) ||
                (lot is not null &&
                (line.Description != lot.Description || OrderSnapshot.AmountValue(line.UnitPrice) != OrderSnapshot.AmountValue(lot.UnitPrice)))))
                issues.Add("terms-changed");
            if (rows.Any(x => !x.Matched || x.Ordered != original) ||
                rows.Select(x => x.SourceOrder).Distinct().Skip(1).Any() ||
                original > 0 && line is not null && ((r.FirstQuantity ?? line.Quantity) != original || line.Quantity < original))
                issues.Add("claims-incomplete");
            if (r.Revision is null || (issues.Count == 0 && (!r.Trusted || r.Status != "PAID"))) issues.Add("untrusted-order");
            orders.Add(new(r.OrderId.ToString(CultureInfo.InvariantCulture),r.Revision,line?.Quantity,reserved,
                issues.Count == 0 ? line!.Quantity - reserved : null,issues));
            blockers.UnionWith(issues);
        }
        if (orders.Count == 0) blockers.Add("untrusted-order");

        // Keep a blocked bin's physical counts visible. Only fully reconciled,
        // unaffected bins can contribute to the hypothetical supply.
        var complete = blockers.All(b => b is "archived-bin" or "count-shortage");
        long? incremental = complete ? orders.Sum(o => o.IncrementalQuantity!.Value) : null;
        long? eligible = complete ? positions.Where(p => p.Blockers.Count == 0).Sum(p => (long)p.UnclaimedQuantity) : null;
        return new(listing, orders, positions, incremental, eligible,
            incremental - eligible is long gap ? Math.Max(0, gap) : null, blockers.Order(StringComparer.Ordinal).ToList());
    }
}
