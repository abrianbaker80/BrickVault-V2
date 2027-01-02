using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class CustomerDemand
{
    private sealed record FinishedSource(Guid Binding, DateTime Effective, bool Usable, ObservedInventoryLot Lot, long? ShippedOrder);

    // The binding is already locked against retirement by the order collector.
    // Lock the physical rows as well so an inspection cannot race acquisition.
    private static async Task MatchFinished(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId,
        OrderRevision order, List<DemandPlan> plans, CancellationToken token)
    {
        var lots = plans.Where(p => p.BindingId is null && p.State != "cancelled").Select(p => p.Lot).ToArray();
        if (lots.Length == 0) return;
        await using (var gate = Query(connection, tx, "SELECT brickvault.lock_finished_order_sources($1)", lots))
            await gate.ExecuteNonQueryAsync(token);
        var sources = (await Rows(connection, tx, """
            SELECT binding_id,recorded_at,usable,inventory_id::text,scope,item_number,item_type,condition,
                   completeness,color_id,quantity,description,stock_room_id,unit_price,shipped_order_id
            FROM brickvault.finished_order_sources WHERE inventory_id=ANY($1)
            """, r => new FinishedSource(r.GetGuid(0), r.GetDateTime(1), r.GetBoolean(2), ObservedInventoryLot.Read(r, 3), Optional<long>(r,14)),
            token, lots)).ToDictionary(s => s.Lot.InventoryId);
        if (sources.Count == 0) return;
        var amendments = await LotOwnership.ReadAmendments(connection, tx, orderId, order.Revision, sources.Keys.ToArray(), token);
        var (ordered, timeReason) = LotOwnershipRules.OrderTime(order.DateOrdered, amendments.FirstObservation ?? order.ObservedAt);
        var lines = order.Lines.ToDictionary(line => line.InventoryId);
        for (var i = 0; i < plans.Count; i++)
        {
            var plan = plans[i];
            var id = DecimalId(plan.Lot);
            if (plan.State == "cancelled" || !sources.TryGetValue(id, out var source)) continue;
            var line = lines[id];
            var amendment = amendments.Change(id);
            var reason = timeReason ?? FinishedMismatch(line, order.Cost.CurrencyCode, source.Lot,
                source.Effective, ordered!.Value, amendment, source.Usable);
            if (reason is null && source.ShippedOrder is long buyer && buyer != orderId)
                reason = "finished_source_shipped";
            if (reason is null && plan.Previous?.FinishedBinding is Guid prior && prior != source.Binding)
                reason = "finished_binding_changed";
            plans[i] = reason is null
                ? plan with { FinishedBinding = source.Binding, State = "active", Reason = null, ProtectedQuantity = line.Quantity }
                : plan with { State = "review", Reason = reason };
        }
    }

    internal static string? FinishedMismatch(OrderRevisionLine line, string? currency, ObservedInventoryLot lot,
        DateTime effective, DateTime ordered, OrderLineAmendment? amendment, bool usable)
    {
        if (amendment is null ? !LotOwnershipRules.Contains(effective, null, ordered)
            : !LotOwnershipRules.CoversAcquisition(effective, null, ordered, amendment))
            return "finished_acquisition_unverified";
        if (!LotOwnershipRules.SameOrderTerms(line, lot)) return "finished_terms_changed";
        if (currency != "USD" || line.CurrencyCode != "USD" || line.UnitPrice is null ||
            OrderSnapshot.AmountValue(line.UnitPrice) != OrderSnapshot.AmountValue(lot.UnitPrice))
            return "finished_price_unverified";
        return usable ? null : "finished_inspection_required";
    }

    private static async Task RetainPickedClaims(NpgsqlConnection c, NpgsqlTransaction tx, long orderId,
        List<DemandPlan> plans, CancellationToken token)
    {
        if (!plans.Any(p => p.State == "cancelled" && p.Previous?.FinishedReserved == true)) return;
        var picked = await Rows(c, tx, """
            SELECT inventory_id FROM brickvault.picked_finished_claims WHERE order_id=$1
            UNION
            SELECT inventory_id FROM brickvault.open_finished_return_reviews WHERE order_id=$1
            """,
            r => r.GetInt64(0), token, orderId);
        for (int i = 0; i < plans.Count; i++)
        {
            var plan = plans[i];
            if (plan.State == "cancelled" && plan.Previous is { FinishedReserved: true } prior && picked.Contains(plan.Lot))
                plans[i] = plan with { State = "review", Reason = "finished_restore_required", ProtectedQuantity = 1,
                    FinishedBinding = prior.FinishedBinding };
        }
    }

    // Called after the inspected movement in the same transaction. An undo
    // on a live line puts the unit back under its original buyer's claim.
    internal static async Task ReleaseRestored(NpgsqlConnection c, NpgsqlTransaction tx, long orderId, int revision,
        long lot, Guid eventId, Guid binding, CancellationToken token)
    {
        var claim = (await Demands(c, tx, orderId, token)).Single(d => d.Id == eventId);
        if (claim.Reason != "finished_restore_required" || claim.Revision != revision || claim.Quantity != 0) return;
        var order = await OrderRevisions.Revision(c, tx, orderId, revision, token);
        if (order is null || !(order.Status == "CANCELLED" ||
            (OpenStatus(order.Status) && order.Lines.All(l => l.InventoryId != DecimalId(lot)))) ||
            await FirstUncertainRevision(c, tx, orderId, revision, token) is not null ||
            await OpeningReservations.Protected(c, tx, orderId, token)) return;
        await Append(c, tx, orderId, revision, lot, null, "cancelled", null, 0, 0, [], token);
        await ReassignFinished(c, tx, binding, token);
    }

    private static async Task SaveFinished(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int revision,
        DemandPlan plan, Guid binding, CancellationToken token)
    {
        var reserved = plan.Previous?.FinishedReserved == true;
        if (!reserved && plan.State == "active")
        {
            await using var occupied = Query(connection, tx, """
                SELECT 1 FROM brickvault.current_finished_buyers WHERE finished_binding_id=$1
                UNION ALL SELECT 1 FROM brickvault.finished_order_sources WHERE binding_id=$1 AND shipped_order_id IS NOT NULL
                """, binding);
            if (await occupied.ExecuteScalarAsync(token) is null)
                reserved = !await ReassignFinished(connection, tx, binding, token, orderId);
        }
        await Append(connection, tx, orderId, revision, plan.Lot, null, plan.State, plan.Reason, plan.Quantity,
            plan.ProtectedQuantity, [], token, finishedBinding: binding, finishedReserved: reserved);
    }

    // A release or a completed reinspection may leave the unit free. Honor
    // earlier eligible waiters even when a later buyer is read first.
    private static async Task<bool> ReassignFinished(NpgsqlConnection connection, NpgsqlTransaction tx, Guid binding,
        CancellationToken token, long? incoming = null)
    {
        var candidates = await Rows(connection, tx, """
            SELECT d.order_id,d.inventory_id,d.revision FROM brickvault.current_customer_demands d
            WHERE d.finished_binding_id=$1 AND d.state='active' AND NOT d.finished_reserved
              AND NOT EXISTS (SELECT FROM brickvault.finished_order_sources s WHERE s.binding_id=$1 AND s.shipped_order_id IS NOT NULL)
            ORDER BY (SELECT min(e.sequence_no) FROM brickvault.sim_customer_demand_events e
                WHERE e.order_id=d.order_id AND e.inventory_id=d.inventory_id AND e.finished_binding_id=$1
                  AND e.state='active' AND e.sequence_no>coalesce((SELECT max(c.sequence_no)
                    FROM brickvault.sim_customer_demand_events c WHERE c.order_id=d.order_id
                    AND c.inventory_id=d.inventory_id AND c.state='cancelled'),0)),d.order_id
            """, r => (Id: r.GetInt64(0), Lot: r.GetInt64(1), Revision: r.GetInt32(2)), token, binding);
        foreach (var (id, lot, revision) in candidates)
        {
            if (id == incoming) return false;
            var order = await OrderRevisions.Revision(connection, tx, id, null, token);
            if (order is null || order.Revision != revision || !OpenStatus(order.Status) ||
                !await Trusted(connection, tx, id, token) || await OpeningReservations.Protected(connection, tx, id, token) ||
                await FirstUncertainRevision(connection, tx, id, revision, token) is not null) continue;
            var line = order.Lines.SingleOrDefault(l => l.InventoryId == DecimalId(lot));
            if (line is null) continue;
            var previous = (await Demands(connection, tx, id, token)).Single(d => d.InventoryId == lot);
            List<DemandPlan> plans = [new(lot, line.Quantity, previous.ProtectedQuantity, null, "review", null, previous)];
            await MatchFinished(connection, tx, id, order, plans, token);
            if (plans[0].State != "active" || plans[0].FinishedBinding != binding) continue;
            await Append(connection, tx, id, revision, lot, null, "active", null, line.Quantity,
                line.Quantity, [], token, finishedBinding: binding, finishedReserved: true);
            return true;
        }
        return false;
    }
}
