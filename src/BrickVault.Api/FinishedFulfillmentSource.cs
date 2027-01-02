using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// A finished build has one identity, even if several purchases supplied it.
// It stays separate from receipt positions and their pick commands.
internal sealed record FinishedFulfillmentSource(string InventoryId, Guid EventId, Guid PositionId,
    Guid LocationId, string BinCode, Guid BindingId, bool Reserved, bool InspectionRequired, bool Review,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] CatalogRow? Catalog,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? PickId,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ToteCode,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? PackId,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? ParcelId,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ParcelLabel)
{
    internal const string Header = "X-BrickVault-Finished-Fulfillment";

    internal static int Version(HttpContext context, string name = Header) =>
        context.Request.Headers[name].ToString() switch { "1" => 1, "2" => 2, "3" => 3, _ => 0 };

    internal static async Task<List<FinishedFulfillmentSource>> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, int version, CancellationToken token)
    {
        // Order and custody each read this projection in their own repeatable-read
        // snapshot. A later allocation can change the event without changing the
        // order revision. A transfer or count can change the unit independently.
        var sources = await Rows(connection, tx, """
            WITH latest AS (
                SELECT revision FROM brickvault.sim_order_revisions WHERE order_id=$1 ORDER BY revision DESC LIMIT 1
            )
            SELECT d.inventory_id::text,d.id,b.position_id,o.location_id,l.code,d.finished_binding_id,
                   d.finished_reserved,o.review_required,d.state='review' OR o.review_required OR d.revision<>v.revision,
                   o.catalog,o.set_contents,t.pick_id,t.tote_code,t.pack_id,t.parcel_id,t.parcel_label
            FROM brickvault.current_customer_demands d
            JOIN brickvault.finished_ownership_events b ON b.command_id=d.finished_binding_id
            JOIN brickvault.onhand_project_outputs o ON o.command_id=b.position_id
            JOIN brickvault.locations l ON l.id=o.location_id
            LEFT JOIN brickvault.finished_totes t ON t.position_id=b.position_id AND t.order_id=d.order_id
            CROSS JOIN latest v
            WHERE d.order_id=$1 AND NOT EXISTS (SELECT FROM brickvault.finished_shipments s WHERE s.position_id=b.position_id)
            ORDER BY l.code COLLATE "C",d.inventory_id
            """, r => new FinishedFulfillmentSource(r.GetString(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3),
                r.GetString(4), r.GetGuid(5), r.GetBoolean(6), r.GetBoolean(7), r.GetBoolean(8),
                version >= 2 ? FinishedStock.Catalog(r, 9) : null, version >= 2 ? SetContents.Read(r, 10) : null,
                Optional<Guid>(r, 11), r.IsDBNull(12) ? null : r.GetString(12),
                Optional<Guid>(r, 13), Optional<Guid>(r, 14), r.IsDBNull(15) ? null : r.GetString(15)), token, orderId);
        if (sources.Count == 0) return sources;
        if (version == 0 || (version < 2 && sources.Any(item => item.PickId.HasValue)) ||
            (version < 3 && sources.Any(item => item.PackId.HasValue)))
            throw new Fault(426, "finished_fulfillment_upgrade_required",
                "Update Workbench to view this order's finished items and buyer reservations.");
        if (!await CustomerDemand.Trusted(connection, tx, orderId, token))
            return sources.Select(item => item with { Review = true }).ToList();
        return sources;
    }
}
