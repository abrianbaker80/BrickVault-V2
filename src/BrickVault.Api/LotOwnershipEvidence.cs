using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class LotOwnership
{
    private sealed record CandidateOffer(LotOwnershipOffer Offer, bool Eligible, bool Current, bool ConfirmedOrigin, bool VerifiedBacking);
    private sealed record BackingEvidence(Guid OfferId, LotOwnershipBacking Backing, bool Verified);
    private sealed record CurrentCatalog(Guid CatalogId, int OfferRevision, int CatalogRevision, bool Eligible)
    {
        internal bool Verifies(LotOwnershipOffer offer) => Eligible && CatalogId == offer.CatalogId &&
            OfferRevision == offer.CatalogRevision && CatalogRevision == offer.CatalogRevision;
    }

    private static async Task<LotOwnershipPage> Candidate(NpgsqlConnection connection, NpgsqlTransaction tx,
        long inventoryId, Guid? offerId, CancellationToken token)
    {
        var observation = (await Rows(connection, tx, """
            WITH latest AS (SELECT id FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 1)
            SELECT w.id,s.recorded_at,l.inventory_id::text,l.scope,l.item_number,l.item_type,l.condition,l.completeness,
                l.color_id,l.quantity,l.description,l.stock_room_id,l.unit_price
            FROM latest w
            JOIN brickvault.sim_inventory_scopes available ON available.sweep_id=w.id AND available.scope='Y' AND available.status='read'
            JOIN brickvault.sim_inventory_scopes stockroom ON stockroom.sweep_id=w.id AND stockroom.scope='S' AND stockroom.status='read'
            LEFT JOIN brickvault.sim_inventory_lots l ON l.sweep_id=w.id AND l.inventory_id=$1
            LEFT JOIN brickvault.sim_inventory_scopes s ON s.sweep_id=w.id AND s.scope=l.scope
            """, row => (SweepId: (Guid?)row.GetGuid(0), ObservedAt: Optional<DateTime>(row, 1),
                Lot: row.IsDBNull(2) ? null : ObservedInventoryLot.Read(row, 2)),
            token, inventoryId)).SingleOrDefault();
        var history = await Bindings(connection, tx, [inventoryId], token);
        var selected = offerId is Guid id ? await Offer(connection, tx, id, token) : null;
        var offer = selected?.Offer;
        var reasons = new List<string>();
        if (observation.SweepId is null) reasons.Add("complete_sweep_required");
        else if (observation.Lot is null) reasons.Add("lot_not_observed");
        if (history.Any(binding => binding.RetiredAt is null)) reasons.Add("lot_already_bound");
        // Finished stock and admitted openings never become receipt-backed offers.
        await using var otherOrigin = Query(connection, tx, """
            SELECT 1 FROM brickvault.finished_ownership_events WHERE inventory_id=$1
            UNION ALL SELECT 1 FROM brickvault.opening_stock_scopes WHERE listing=$1::text LIMIT 1
            """, inventoryId);
        if (await otherOrigin.ExecuteScalarAsync(token) is not null) reasons.Add("lot_has_other_owner");
        if (offerId.HasValue && selected is null) reasons.Add("unknown_offer");
        if (selected is not null && offer is not null)
        {
            if (history.Any(binding => binding.OfferId != offer.Id)) reasons.Add("lot_has_other_owner");
            await using var active = Query(connection, tx, "SELECT 1 FROM brickvault.current_sim_lot_bindings WHERE offer_id=$1", offer.Id);
            if (await active.ExecuteScalarAsync(token) is not null) reasons.Add("offer_already_bound");
            if (!selected.ConfirmedOrigin || !selected.Eligible || !selected.Current ||
                (observation.Lot is { } lot && (!LotOwnershipRules.SameVariant(lot, offer) ||
                    (offer.BuyerDescription is not null && lot.Description != offer.BuyerDescription)))) reasons.Add("incompatible_offer");
            if (!offer.PriceScaleVerified) reasons.Add("price_unverified");
            if (!selected.VerifiedBacking || offer.BackedQuantity <= 0) reasons.Add("unverified_backing");
        }
        var inventory = DecimalId(inventoryId);
        var selection = observation.SweepId.HasValue && observation.Lot is not null && offer is not null
            ? TokenFor(BindKind, new { observation.SweepId, observation.ObservedAt, observation.Lot, offer, reasons, history }) : null;
        return new(Source, inventory, observation.SweepId, observation.ObservedAt, observation.Lot, offer, selection, reasons, history);
    }

    private static async Task<CandidateOffer?> Offer(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token) =>
        (await Offers(connection, tx, [id], token)).SingleOrDefault();

    private static async Task<List<CandidateOffer>> Offers(NpgsqlConnection connection, NpgsqlTransaction tx, Guid[] ids, CancellationToken token)
    {
        var backing = (await CurrentBacking(connection, tx, ids, token)).ToLookup(position => position.OfferId);
        return await Rows(connection, tx, """
            SELECT id,purchase_id,catalog_id,catalog_revision,item_number,item_type,condition,color_state,
                color_id,completeness,currency,unit_price_minor,set_contents,integration_eligible,current_revision,
                confirmed_origin,variant,price_scale_verified,buyer_description FROM brickvault.read_offer_with_description($1::uuid[])
            """, row =>
            {
                var positions = backing[row.GetGuid(0)];
                var evidence = positions.Select(position => position.Backing).ToArray();
                return new CandidateOffer(new LotOwnershipOffer(row.GetGuid(0), row.GetGuid(1), row.GetGuid(2), row.GetInt32(3),
                    row.GetString(4), row.GetString(5), row.GetString(6), row.GetString(7), Optional<int>(row, 8), row.GetString(9),
                    OptionalText(row, 16), row.GetString(10), row.GetInt32(11), OfferPriceScale.CanInterpret(row.GetString(10), row.GetBoolean(17)),
                    SetContents.Read(row, 12), evidence.Sum(position => position.Quantity), evidence, OptionalText(row, 18)),
                    row.GetBoolean(13) && (row.GetString(5) != "set" || !row.IsDBNull(12)), row.GetBoolean(14), row.GetBoolean(15),
                    positions.All(position => position.Verified));
            }, token, ids);
    }

    private static Task<List<BackingEvidence>> CurrentBacking(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid[] offers, CancellationToken token) => offers.Length == 0 ? Task.FromResult(new List<BackingEvidence>()) : Rows(connection, tx, """
        SELECT b.offer_id,p.purchase_id,p.delivery_id,p.id,p.location_id,l.code,b.quantity,
            b.quantity>0 AND p.catalog_id=o.catalog_id AND p.catalog_revision=o.catalog_revision AND
            sc.set_contents IS NOT DISTINCT FROM o.set_contents AND
            p.quantity >= (SELECT sum(other.quantity) FROM brickvault.current_offer_backing other WHERE other.placement_id=p.id)
                + COALESCE((SELECT sum(remaining_quantity) FROM brickvault.current_build_holds WHERE position_id=p.id),0)
                + COALESCE((SELECT quantity FROM brickvault.current_buyer_reservation_totals WHERE position_id=p.id),0)
                + COALESCE((SELECT quantity FROM brickvault.current_position_quarantine WHERE position_id=p.id),0) AND
            NOT EXISTS (SELECT 1 FROM brickvault.stock_shortage_cases WHERE position_id=p.id AND resolved_by_command_id IS NULL)
        FROM brickvault.current_offer_backing b JOIN brickvault.current_placement_stock p ON p.id=b.placement_id
        JOIN brickvault.offers o ON o.id=b.offer_id JOIN brickvault.locations l ON l.id=p.location_id
        LEFT JOIN brickvault.position_set_contents sc ON sc.position_id=p.id
        WHERE b.offer_id=ANY($1::uuid[]) ORDER BY b.offer_id,p.purchase_id,p.id
        """, row => new BackingEvidence(row.GetGuid(0), new(row.GetGuid(1), row.GetGuid(2), row.GetGuid(3), row.GetGuid(4),
            row.GetString(5), row.GetInt32(6)), row.GetBoolean(7)), token, offers);

    private static Task<List<(string Lot, BackingEvidence Share)>> BuyerBacking(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, Guid[] offers, CancellationToken token) => offers.Length == 0
        ? Task.FromResult(new List<(string Lot, BackingEvidence Share)>()) : Rows(connection, tx, """
            SELECT r.inventory_id::text,r.offer_id,p.purchase_id,p.delivery_id,p.id,p.location_id,l.code,r.quantity,
                p.catalog_id=o.catalog_id AND p.catalog_revision=o.catalog_revision AND
                sc.set_contents IS NOT DISTINCT FROM o.set_contents AND p.quantity>=r.quantity
            FROM brickvault.current_buyer_reservations r JOIN brickvault.current_placement_stock p ON p.id=r.position_id
            JOIN brickvault.offers o ON o.id=r.offer_id JOIN brickvault.locations l ON l.id=p.location_id
            LEFT JOIN brickvault.position_set_contents sc ON sc.position_id=p.id
            WHERE r.order_id=$1 AND r.offer_id=ANY($2::uuid[]) ORDER BY r.inventory_id,p.purchase_id,p.id
            """, row => (row.GetString(0), new BackingEvidence(row.GetGuid(1), new(row.GetGuid(2), row.GetGuid(3), row.GetGuid(4),
                row.GetGuid(5), row.GetString(6), row.GetInt32(7)), row.GetBoolean(8))), token, orderId, offers);

    private static Task<List<LotOwnershipBinding>> Bindings(NpgsqlConnection connection, NpgsqlTransaction tx,
        long[] inventoryIds, CancellationToken token) => Rows(connection, tx, """
        SELECT b.id,b.command_id,b.offer_id,b.inventory_id::text,b.sweep_id,s.recorded_at,b.effective_at,r.retired_at,
            r.command_id,r.reason,b.reason,b.set_contents,b.offer_evidence,
            l.inventory_id::text,l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,l.quantity,l.description,l.stock_room_id,l.unit_price
        FROM brickvault.sim_lot_bindings b
        JOIN brickvault.sim_inventory_lots l ON l.sweep_id=b.sweep_id AND l.inventory_id=b.inventory_id
        JOIN brickvault.sim_inventory_scopes s ON s.sweep_id=b.sweep_id AND s.scope=l.scope
        LEFT JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id
        WHERE b.inventory_id=ANY($1::bigint[]) ORDER BY b.effective_at DESC,b.id
        """, row => new LotOwnershipBinding(row.GetGuid(0), row.GetGuid(1), row.GetGuid(2), row.GetString(3), row.GetGuid(4),
            row.GetDateTime(5), row.GetDateTime(6), Optional<DateTime>(row, 7), Optional<Guid>(row, 8), OptionalText(row, 9),
            row.GetString(10), SetContents.Read(row, 11), ObservedInventoryLot.Read(row, 13), ReadEvidence<LotOwnershipOffer>(row, 12)),
        token, inventoryIds);

    private static async Task<OrderRevision> AcceptedOrder(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, int revision, CancellationToken token) => await OrderRevisions.Revision(connection, tx, orderId, revision, token) ??
        throw new Fault(404, "unknown_order_revision", "The selected accepted order revision does not exist.");

    internal static async Task<OrderAmendmentHistory> ReadAmendments(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, int revision, string[] inventoryIds, CancellationToken token)
    {
        var history = new OrderAmendmentHistory();
        await using var command = Query(connection, tx, """
            SELECT v.observed_at,COALESCE((SELECT jsonb_agg(lot) FROM jsonb_array_elements(v.evidence->'lines') AS details(lot)
                WHERE lot->>'inventoryId'=ANY($3::text[])),'[]'::jsonb)
            FROM brickvault.sim_order_revisions v WHERE v.order_id=$1 AND v.revision<=$2 ORDER BY v.revision
            """, orderId, revision, inventoryIds);
        await using var reader = await command.ExecuteReaderAsync(token);
        while (await reader.ReadAsync(token))
            history.Observe(reader.GetDateTime(0), ReadEvidence<OrderRevisionLine[]>(reader, 1));
        return history;
    }

    private static async Task<Dictionary<Guid, CurrentCatalog>> ReadCatalogs(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid[] offers, CancellationToken token) => (await Rows(connection, tx, """
        SELECT o.id,o.catalog_id,o.catalog_revision,c.revision,c.integration_eligible
        FROM brickvault.offers o JOIN brickvault.catalog c ON c.id=o.catalog_id WHERE o.id=ANY($1::uuid[])
        """, row => (Id: row.GetGuid(0), Catalog: new CurrentCatalog(row.GetGuid(1), row.GetInt32(2), row.GetInt32(3), row.GetBoolean(4))),
        token, offers)).ToDictionary(row => row.Id, row => row.Catalog);

    internal static async Task<List<OrderLotOwnershipLine>> OrderLines(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId,
        OrderRevision order, IReadOnlyList<OrderRevisionLine> lines, CancellationToken token, bool useSavedResolution = true)
    {
        if (lines.Count == 0) return [];
        var ids = lines.Select(line => long.Parse(line.InventoryId, System.Globalization.CultureInfo.InvariantCulture)).ToArray();
        var history = (await Bindings(connection, tx, ids, token)).ToLookup(binding => binding.InventoryId);
        var stored = (await Rows(connection, tx, """
            SELECT DISTINCT ON (inventory_id) inventory_id::text,id,command_id,recorded_at,state,reason,binding_id,backing
            FROM brickvault.sim_order_lot_resolutions WHERE order_id=$1 AND revision=$2 AND inventory_id=ANY($3::bigint[])
            ORDER BY inventory_id,sequence_no DESC
            """, row => (Id: row.GetString(0), Receipt: new OrderLotResolution(row.GetGuid(1), row.GetGuid(2), row.GetDateTime(3),
                row.GetString(4), OptionalText(row, 5), Optional<Guid>(row, 6), ReadEvidence<LotOwnershipBacking[]>(row, 7))),
            token, orderId, order.Revision, ids)).ToDictionary(row => row.Id, row => row.Receipt);
        var amendments = await ReadAmendments(connection, tx, orderId, order.Revision, lines.Select(line => line.InventoryId).ToArray(), token);
        var (orderedAt, timeReason) = LotOwnershipRules.OrderTime(order.DateOrdered, amendments.FirstObservation ?? order.ObservedAt);
        var original = lines.ToDictionary(line => line.InventoryId, line => history[line.InventoryId]
            .Where(binding => orderedAt is DateTime date && LotOwnershipRules.Contains(binding.EffectiveAt, binding.RetiredAt, date)).ToList());
        var matched = lines.ToDictionary(line => line.InventoryId, line => amendments.Change(line.InventoryId) is { } change
            ? history[line.InventoryId].Where(binding => orderedAt is DateTime date &&
                LotOwnershipRules.CoversAcquisition(binding.EffectiveAt, binding.RetiredAt, date, change)).ToList()
            : original[line.InventoryId]);
        var offerIds = matched.Values.Where(bindings => bindings.Count == 1).Select(bindings => bindings[0].OfferId).Distinct().ToArray();
        var current = (await CurrentBacking(connection, tx, offerIds, token)).ToLookup(position => position.OfferId);
        var buyer = (await BuyerBacking(connection, tx, orderId, offerIds, token)).ToLookup(share => share.Lot, share => share.Share);
        var catalogs = await ReadCatalogs(connection, tx, offerIds, token);
        return lines.Select(line =>
        {
            stored.TryGetValue(line.InventoryId, out var saved);
            if (useSavedResolution && saved?.State == "resolved")
                return new OrderLotOwnershipLine(line.InventoryId, line.Quantity, "resolved", null, null,
                    history[line.InventoryId].Single(binding => binding.Id == saved.BindingId), saved.Backing, saved);

            var eligible = matched[line.InventoryId];
            var binding = eligible.Count == 1 ? eligible[0] : null;
            var positions = binding is null ? [] : current[binding.OfferId].Concat(buyer[line.InventoryId].Where(share => share.OfferId == binding.OfferId)).ToArray();
            var backing = positions.GroupBy(position => position.Backing.PositionId)
                .Select(source => source.First().Backing with { Quantity = source.Sum(position => position.Backing.Quantity) })
                .OrderBy(position => position.PurchaseId).ThenBy(position => position.PositionId).ToArray();
            var amendment = amendments.Change(line.InventoryId);
            var reason = timeReason ?? (eligible.Count > 1 ? "ambiguous_binding" : binding is null
                ? amendment is null ? "no_historical_binding" : "amendment_time_unverified" :
                !LotOwnershipRules.SameOrderTerms(line, binding.Lot) ? "order_lot_mismatch" :
                catalogs.GetValueOrDefault(binding.OfferId)?.Verifies(binding.Offer) != true ? "catalog_unverified" :
                positions.Any(position => !position.Verified) ? "unverified_backing" :
                backing.Sum(position => position.Quantity) < line.Quantity ? "insufficient_backing" : null);
            if (binding is null && reason == "amendment_time_unverified" && amendment?.IncludesOriginalLine == true &&
                original[line.InventoryId].Count == 1)
                binding = original[line.InventoryId][0];
            var selection = TokenFor(ResolveKind, new { orderId = DecimalId(orderId), order.Revision, order.RequestId, line,
                binding, backing, reason, amendment, previousReview = saved?.Id });
            return new OrderLotOwnershipLine(line.InventoryId, line.Quantity, reason is null ? "ready" : "review", reason,
                selection, binding, backing, saved);
        }).ToList();
    }
}
