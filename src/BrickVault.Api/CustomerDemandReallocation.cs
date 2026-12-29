using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class CustomerDemand
{
    // The caller already holds the allocation lock and purchase locks for these positions.
    private static async Task ReassignFreedStock(NpgsqlConnection connection, NpgsqlTransaction tx,
        long changedOrder, Guid[] priorEvents, CancellationToken token)
    {
        var positions = (await Rows(connection, tx, """
            SELECT DISTINCT position_id FROM brickvault.sim_customer_demand_allocations WHERE event_id=ANY($1::uuid[])
            """, row => row.GetGuid(0), token, priorEvents)).ToHashSet();
        if (positions.Count == 0) return;

        var waiting = await Rows(connection, tx, """
            SELECT d.order_id,d.inventory_id FROM brickvault.current_customer_demands d
            JOIN brickvault.sim_lot_bindings b ON b.id=d.binding_id
            WHERE d.order_id<>$1 AND d.state='active'
            AND NOT EXISTS (SELECT FROM brickvault.opening_reservations v WHERE v.remote_order=d.order_id) AND d.required_quantity>(
                SELECT COALESCE(sum(quantity),0) FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id)
            AND (EXISTS (SELECT FROM jsonb_array_elements(b.offer_evidence->'backing') AS recorded(item)
                    WHERE (item->>'positionId')::uuid=ANY($2::uuid[]))
                OR EXISTS (SELECT FROM brickvault.current_offer_backing s WHERE s.offer_id=b.offer_id AND s.placement_id=ANY($2))
                OR EXISTS (SELECT FROM brickvault.current_buyer_reservations r WHERE r.offer_id=b.offer_id AND r.position_id=ANY($2)))
            ORDER BY (SELECT min(e.sequence_no) FROM brickvault.sim_customer_demand_events e WHERE e.order_id=d.order_id
                AND e.inventory_id=d.inventory_id AND e.binding_id=d.binding_id AND e.state='active'
                AND e.sequence_no>COALESCE((SELECT max(c.sequence_no) FROM brickvault.sim_customer_demand_events c
                    WHERE c.order_id=d.order_id AND c.inventory_id=d.inventory_id AND c.state='cancelled'),0)),d.order_id,d.inventory_id
            """, row => (Order: row.GetInt64(0), Lot: row.GetInt64(1)), token, changedOrder, positions.ToArray());

        foreach (var (orderId, lotId) in waiting)
        {
            if (!await Trusted(connection, tx, orderId, token)) continue;
            var order = await OrderRevisions.Revision(connection, tx, orderId, null, token);
            if (order is null || !OpenStatus(order.Status)) continue;
            var previous = (await Demands(connection, tx, orderId, token)).Single(d => d.InventoryId == lotId);
            var line = order.Lines.SingleOrDefault(l => l.InventoryId == DecimalId(lotId));
            if (previous.Revision != order.Revision || line is null) continue;
            var identity = (await LotOwnership.OrderLines(connection, tx, orderId, order, [line], token, useSavedResolution: false)).Single();
            if (identity.Binding?.Id != previous.BindingId ||
                identity.Reason is not (null or "insufficient_backing" or "unverified_backing")) continue;
            var plan = new DemandPlan(lotId, line.Quantity, previous.ProtectedQuantity, previous.BindingId, "active", null, previous);
            await Change(connection, tx, orderId, order.Revision, plan, token, positions);
        }
    }
}
