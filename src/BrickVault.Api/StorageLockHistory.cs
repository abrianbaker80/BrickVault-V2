using System.Data;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record StorageHistoryPosition(Guid PositionId, Guid LocationId, string Code, string Origin,
    string Condition, int Introduced, long Remaining);
internal sealed record StorageLockHistory(DateTime AsOf, Guid LocationId, int Version, BinLockPart Part,
    List<StorageHistoryPosition> Positions, Guid? NextAfter);

internal sealed partial class StorageRules
{
    public async Task<StorageLockHistory> LockHistory(Guid locationId, int version, Guid? after, CancellationToken token)
    {
        if (locationId == Guid.Empty || version < 1 || after == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var part = (await Rows(connection, tx, """
            SELECT catalog_id,source,item_number,variant,color_id FROM (
                SELECT * FROM brickvault.bin_lock_events WHERE location_id=$1 ORDER BY version DESC LIMIT 1
            ) current_lock WHERE version=$2 AND catalog_id IS NOT NULL
            """, r => new BinLockPart(r.GetGuid(0), r.GetString(1), r.GetString(2),
                r.IsDBNull(3) ? null : r.GetString(3), r.GetInt32(4)), token, locationId, version)).SingleOrDefault()
            ?? throw new Fault(409, "bin_lock_stale", "Reload the bin lock to review its current history.");

        // Include emptied positions, not just the current holdings. Position
        // quantities describe separate custody steps and must never be summed
        // as receipts. Both conditions belong to the same part/color lock.
        var rows = await Rows(connection, tx, """
            WITH positions AS (
                SELECT id,location_id,catalog_id,catalog_revision,introduced_quantity,'receipt' AS origin
                FROM brickvault.placement_positions
                UNION ALL
                SELECT position_id,location_id,catalog_id,catalog_revision,quantity,'opening'
                FROM brickvault.opening_stock_scopes
                UNION ALL
                SELECT command_id,location_id,catalog_id,catalog_revision,1,'project-output'
                FROM brickvault.current_project_outputs
            ), page AS (
                SELECT p.id,p.location_id,l.code,p.origin,i.condition,p.introduced_quantity
                FROM positions p JOIN brickvault.locations l ON l.id=p.location_id
                JOIN brickvault.storage_identities i ON i.id=p.catalog_id AND i.revision=p.catalog_revision
                WHERE i.item_type='part' AND i.source=$1 AND i.item_number=$2 AND i.variant IS NOT DISTINCT FROM $3
                    AND i.color_state='known' AND i.color_id=$4 AND ($5::uuid IS NULL OR p.id>$5)
                ORDER BY p.id LIMIT 26
            )
            SELECT p.id,p.location_id,p.code,p.origin,p.condition,p.introduced_quantity,coalesce(s.quantity,0)::bigint
            FROM page p LEFT JOIN brickvault.physical_stock_positions s ON s.position_id=p.id AND s.origin=p.origin AND s.location_id=p.location_id
            ORDER BY p.id
            """, r => new StorageHistoryPosition(r.GetGuid(0), r.GetGuid(1), r.GetString(2), r.GetString(3),
                r.GetString(4), r.GetInt32(5), r.GetInt64(6)), token, part.Source, part.ItemNumber,
            Nullable(NpgsqlDbType.Text, part.Variant), part.ColorId, Nullable(NpgsqlDbType.Uuid, after));
        Guid? next = null;
        if (rows.Count > 25)
        {
            rows.RemoveAt(25);
            next = rows[^1].PositionId;
        }
        return new(asOf, locationId, version, part, rows, next);
    }
}
