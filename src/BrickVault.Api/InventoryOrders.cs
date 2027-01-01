using System.Data;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record InventoryOrder(string OrderId, int LotRevision, int LotQuantity, DateTime LotObservedAt,
    int LatestRevision, string LatestStatus, string LatestRead, bool ReviewRequired);
internal sealed record InventoryOrderPage(string Source, DateTime AsOf, string InventoryId,
    IReadOnlyList<InventoryOrder> Rows, string? NextBefore);

internal sealed partial class LotOwnership
{
    internal async Task<InventoryOrderPage> InventoryOrders(string inventoryId, string? before, CancellationToken token)
    {
        if (!OrderRevisions.ParseOrderId(inventoryId, out _))
            throw new Fault(400, "invalid_inventory_id", "Choose the simulator listing’s positive inventory ID.");
        long? cursor = null;
        if (before is not null)
        {
            if (!OrderRevisions.ParseOrderId(before, out var number))
                throw new Fault(400, "invalid_order_id", "Choose a positive order number for the next page.");
            cursor = number;
        }

        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        // Select the last matching revision BEFORE joining the latest order state.
        // A removal still has a history. Only accepted revisions establish that a line existed.
        const int limit = 20;
        var orders = await Rows(connection, tx, $"""
            WITH matches AS MATERIALIZED (
                SELECT DISTINCT ON (r.order_id) r.order_id,r.revision,r.observed_at,
                    (SELECT (line->>'quantity')::integer FROM jsonb_array_elements(r.evidence->'lines') line
                     WHERE line->>'inventoryId'=$1) AS quantity
                FROM brickvault.sim_order_revisions r
                WHERE ($2::bigint IS NULL OR r.order_id<$2)
                  AND r.evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',$1::text))
                ORDER BY r.order_id DESC,r.revision DESC LIMIT $3
            )
            SELECT m.order_id::text,m.revision,m.quantity,m.observed_at,current_order.revision,current_order.status,
                   coalesce(last_read.status,'pending'),decision.status IN ('review','interrupted')
            FROM matches m
            CROSS JOIN LATERAL (
                SELECT revision,status FROM brickvault.sim_order_revisions WHERE order_id=m.order_id
                ORDER BY revision DESC LIMIT 1
            ) current_order
            CROSS JOIN LATERAL (
                SELECT a.status FROM brickvault.sim_order_read_requests r
                LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                WHERE r.order_id=m.order_id ORDER BY r.sequence_no DESC LIMIT 1
            ) last_read
            CROSS JOIN LATERAL (
                SELECT a.status FROM brickvault.sim_order_read_requests r
                JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                WHERE r.order_id=m.order_id AND a.status IN {OrderRevisions.ReviewDecisionStatuses}
                ORDER BY r.sequence_no DESC LIMIT 1
            ) decision
            ORDER BY m.order_id DESC
            """, r => new InventoryOrder(r.GetString(0), r.GetInt32(1), r.GetInt32(2), r.GetDateTime(3),
                r.GetInt32(4), r.GetString(5), r.GetString(6), r.GetBoolean(7)),
            token, inventoryId, Nullable(NpgsqlDbType.Bigint, cursor), limit + 1);
        string? next = null;
        if (orders.Count > limit)
        {
            orders.RemoveAt(limit);
            next = orders[^1].OrderId;
        }
        return new(Source, asOf, inventoryId, orders, next);
    }
}
