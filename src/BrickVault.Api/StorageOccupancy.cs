using System.Data;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record StorageLockChoice(BinLockPart Part, long Quantity);
internal sealed record StorageOccupancyBin(LocationRow Location, string? Cabinet, int? Drawer, int? Slot,
    string StorageType, int SortOrder, long Quantity, long NewLots, long UsedLots, long UnknownLots,
    long UnmeasuredQuantity, double KnownMl, decimal? CapacityMl, decimal? FillPercent,
    List<StorageLockChoice> LockChoices);
internal sealed record StorageOccupancy(DateTime AsOf, string PackingMode, int MaxFillPercent,
    List<StorageOccupancyBin> Bins);

internal sealed partial class StorageRules
{
    public async Task<StorageOccupancy> Occupancy(Guid? locationId, CancellationToken token)
    {
        if (locationId == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var policy = await CurrentPolicy(connection, tx, token);
        // Use physical custody, including unsellable stock. Never count an offer,
        // hold or claim as a second placement. Resolve the recorded revision
        // before grouping so a later catalog edit cannot relabel older stock.
        var bins = await Rows(connection, tx, """
            WITH stock AS (
                SELECT location_id,catalog_id,catalog_revision,sum(quantity)::bigint AS qty
                FROM brickvault.physical_stock_positions
                WHERE quantity>0 AND ($1::uuid IS NULL OR location_id=$1)
                GROUP BY location_id,catalog_id,catalog_revision
            ), items AS (
                SELECT s.location_id,s.qty,c.condition,
                    CASE WHEN c.id IS NULL THEN jsonb_build_array(s.catalog_id,s.catalog_revision)
                        ELSE jsonb_build_array(c.source,c.item_type,c.item_number,c.variant,c.color_state,c.color_id,c.condition)
                        END AS sku,
                    m.length_mm*m.width_mm*m.height_mm*100 /
                        CASE WHEN $2='loose' THEN m.loose_percent ELSE m.stacked_percent END AS volume
                FROM stock s
                LEFT JOIN brickvault.storage_identities c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
                LEFT JOIN LATERAL (SELECT * FROM brickvault.storage_items k
                    WHERE k.catalog_id=c.id AND k.catalog_revision=c.revision
                    ORDER BY k.version DESC LIMIT 1) m ON true
            ), contents AS (
                SELECT location_id,sum(qty)::bigint AS units,
                    count(DISTINCT sku) FILTER (WHERE condition='new') AS new_lots,
                    count(DISTINCT sku) FILTER (WHERE condition='used') AS used_lots,
                    count(DISTINCT sku) FILTER (WHERE condition IS NULL OR condition NOT IN ('new','used')) AS unknown_lots,
                    sum(qty) FILTER (WHERE volume IS NULL)::bigint AS unmeasured,
                    sum(volume*qty) AS used_mm3
                FROM items GROUP BY location_id
            ), bins AS (
                SELECT l.id,l.revision,l.code,l.name,b.cabinet,b.drawer,b.slot,
                    coalesce(b.storage_type,'any') AS storage_type,coalesce(b.sort_order,0) AS sort_order,
                    coalesce(t.units,0) AS units,coalesce(t.new_lots,0) AS new_lots,coalesce(t.used_lots,0) AS used_lots,
                    coalesce(t.unknown_lots,0) AS unknown_lots,coalesce(t.unmeasured,0) AS unmeasured,
                    coalesce(t.used_mm3,0) AS used_mm3,b.length_mm*b.width_mm*b.height_mm AS capacity_mm3
                FROM brickvault.locations l LEFT JOIN contents t ON t.location_id=l.id
                LEFT JOIN LATERAL (SELECT * FROM brickvault.storage_bins r WHERE r.location_id=l.id
                    ORDER BY r.version DESC LIMIT 1) b ON true
                WHERE ($1 IS NULL OR l.id=$1) AND NOT EXISTS (
                    SELECT FROM brickvault.location_registry_events e WHERE e.location_id=l.id AND e.kind='archived')
            )
            SELECT id,revision,code,name,cabinet,drawer,slot,storage_type,sort_order,
                units,new_lots,used_lots,unknown_lots,unmeasured,
                round(used_mm3/1000,9)::float8,capacity_mm3/1000,
                CASE WHEN unmeasured=0 AND used_mm3*100/capacity_mm3<1e26
                    THEN round(used_mm3*100/capacity_mm3,2) END
            FROM bins ORDER BY upper(cabinet) NULLS LAST,drawer,slot,sort_order,code,id
            """, r => new StorageOccupancyBin(
                new LocationRow(r.GetGuid(0), r.GetInt32(1), r.GetString(2), r.GetString(3)),
                r.IsDBNull(4) ? null : r.GetString(4), Optional<int>(r, 5), Optional<int>(r, 6),
                r.GetString(7), r.GetInt32(8), r.GetInt64(9), r.GetInt64(10), r.GetInt64(11), r.GetInt64(12),
                r.GetInt64(13), r.GetDouble(14), Optional<decimal>(r, 15), Optional<decimal>(r, 16), []),
            token, Nullable(NpgsqlDbType.Uuid, locationId), policy.PackingMode);
        if (locationId is Guid selected)
        {
            if (bins.Count != 1)
                throw new Fault(409, "storage_rule_stale", "Refresh the active bin before reviewing its contents.");
            // Locks apply to part and color across conditions. Require a current,
            // confirmed identity for the assignment. An unknown or replaced
            // historical identity still consumes physical space above.
            var choices = await Rows(connection, tx, """
                WITH holdings AS (
                    SELECT i.source,i.item_number,i.variant,i.color_id,sum(s.quantity)::bigint AS units
                    FROM brickvault.physical_stock_positions s
                    JOIN brickvault.storage_identities i ON i.id=s.catalog_id AND i.revision=s.catalog_revision
                    WHERE s.location_id=$1 AND s.quantity>0 AND i.item_type='part'
                        AND i.color_state='known' AND i.color_id IS NOT NULL
                    GROUP BY i.source,i.item_number,i.variant,i.color_id
                )
                SELECT c.id,h.source,h.item_number,h.variant,h.color_id,h.units
                FROM holdings h JOIN LATERAL (
                    SELECT id FROM brickvault.catalog x WHERE x.integration_eligible AND x.item_type='part'
                        AND x.color_state='known' AND x.color_id=h.color_id AND x.source=h.source
                        AND x.item_number=h.item_number AND x.variant IS NOT DISTINCT FROM h.variant
                    ORDER BY x.id LIMIT 1
                ) c ON true
                ORDER BY h.units DESC,h.item_number,h.color_id,h.variant,h.source,c.id
                """, r => new StorageLockChoice(new BinLockPart(r.GetGuid(0), r.GetString(1), r.GetString(2),
                    r.IsDBNull(3) ? null : r.GetString(3), r.GetInt32(4)), r.GetInt64(5)), token, selected);
            bins[0].LockChoices.AddRange(choices);
        }
        return new(asOf, policy.PackingMode, policy.MaxFillPercent, bins);
    }
}
