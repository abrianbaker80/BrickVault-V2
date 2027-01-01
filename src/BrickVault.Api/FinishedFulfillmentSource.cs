using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// A finished build has one identity, even if several purchases supplied it.
// It stays separate from receipt positions and their pick commands.
internal sealed record FinishedFulfillmentSource(string InventoryId, Guid EventId, Guid PositionId,
    Guid LocationId, string BinCode, Guid BindingId, bool Reserved, bool InspectionRequired, bool Review)
{
    internal const string Header = "X-BrickVault-Finished-Fulfillment";

    internal static async Task<List<FinishedFulfillmentSource>> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, bool supported, CancellationToken token)
    {
        // Order and custody each read this projection in their own repeatable-read
        // snapshot. A later allocation can change the event without changing the
        // order revision. A transfer or count can change the unit independently.
        var sources = await Rows(connection, tx, """
            WITH latest AS (
                SELECT revision FROM brickvault.sim_order_revisions WHERE order_id=$1 ORDER BY revision DESC LIMIT 1
            )
            SELECT d.inventory_id::text,d.id,b.position_id,o.location_id,l.code,d.finished_binding_id,
                   d.finished_reserved,o.review_required,d.state='review' OR o.review_required OR d.revision<>v.revision
            FROM brickvault.current_customer_demands d
            JOIN brickvault.finished_ownership_events b ON b.command_id=d.finished_binding_id
            JOIN brickvault.current_project_outputs o ON o.command_id=b.position_id
            JOIN brickvault.locations l ON l.id=o.location_id
            CROSS JOIN latest v
            WHERE d.order_id=$1
            ORDER BY l.code COLLATE "C",d.inventory_id
            """, r => new FinishedFulfillmentSource(r.GetString(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3),
                r.GetString(4), r.GetGuid(5), r.GetBoolean(6), r.GetBoolean(7), r.GetBoolean(8)), token, orderId);
        if (sources.Count == 0) return sources;
        if (!supported)
            throw new Fault(426, "finished_fulfillment_upgrade_required",
                "Update Workbench to view this order's finished items and buyer reservations.");
        if (!await CustomerDemand.Trusted(connection, tx, orderId, token))
            return sources.Select(item => item with { Review = true }).ToList();
        return sources;
    }
}
