using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Pricing
{
    internal async Task<PricingLotHistory> History(Guid bindingId, Guid? before, int limit, CancellationToken token)
    {
        CheckPage(before, limit);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var binding = await Lookup(connection, tx, bindingId, token);
        var now = DateTime.UtcNow;
        var decision = await Current(connection, tx, binding, now, token);
        const string timeline = """
            WITH entries AS (
                SELECT id,'control' AS kind FROM brickvault.pricing_controls WHERE binding_id=$1
                UNION ALL SELECT id,'guide' FROM brickvault.pricing_guide_attempts WHERE binding_id=$1
                UNION ALL SELECT batch_id,'batch' FROM brickvault.pricing_batch_lines WHERE binding_id=$1
            ), timeline AS (
                SELECT e.id,e.kind,c.recorded_at FROM entries e JOIN brickvault.pricing_commands c ON c.id=e.id
            )
            """;
        if (before is Guid cursor && !await Any(connection, tx, timeline + """
            SELECT EXISTS(SELECT FROM timeline WHERE id=$2)
            """, token, bindingId, cursor))
            throw new Fault(404, "unknown_pricing_cursor", "The cursor does not identify an event for this pricing lot.");
        var rows = await Rows(connection, tx, timeline + """
            SELECT id,kind,recorded_at FROM timeline
            WHERE ($2::uuid IS NULL OR (recorded_at,id)<(SELECT recorded_at,id FROM timeline WHERE id=$2))
            ORDER BY recorded_at DESC,id DESC LIMIT $3
            """, row => (Id: row.GetGuid(0), Kind: row.GetString(1), At: row.GetDateTime(2)), token,
            bindingId, Nullable(NpgsqlDbType.Uuid, before), limit + 1);
        var events = new List<PricingHistoryEvent>();
        foreach (var item in rows.Take(limit))
        {
            var control = item.Kind == "control" ? await ControlById(connection, tx, item.Id, token) : null;
            var guide = item.Kind == "guide" ? await GuideById(connection, tx, item.Id, token) : null;
            var line = item.Kind == "batch"
                ? (await Rows(connection, tx, $"SELECT {LineFields} {LineTables} WHERE l.batch_id=$1 AND l.binding_id=$2",
                    ReadLine, token, item.Id, bindingId)).Single()
                : null;
            events.Add(new(item.Id, item.At, item.Kind, control, guide, line));
        }
        return new(now, decision.Row, events, rows.Count > limit ? rows[limit-1].Id : null);
    }

    private static async Task<PricingObservation?> Observed(NpgsqlConnection connection, NpgsqlTransaction tx, Binding binding,
        CancellationToken token)
    {
        var result = (await Rows(connection, tx, """
            WITH latest_read AS (
                SELECT evidence,observed_at FROM brickvault.sim_publication_reads
                WHERE complete AND ($4::timestamptz IS NULL OR observed_at<=$4)
                ORDER BY observed_at DESC,id LIMIT 1
            ), latest_sweep AS (
                SELECT available.sweep_id,greatest(available.recorded_at,stockroom.recorded_at) AS observed_at
                FROM brickvault.sim_inventory_scopes available
                JOIN brickvault.sim_inventory_scopes stockroom USING(sweep_id)
                JOIN brickvault.sim_inventory_sweeps sweep ON sweep.id=available.sweep_id
                WHERE available.scope='Y' AND stockroom.scope='S' AND available.status='read' AND stockroom.status='read'
                  AND ($4::timestamptz IS NULL OR greatest(available.recorded_at,stockroom.recorded_at)<=$4)
                ORDER BY sweep.sequence_no DESC LIMIT 1
            ), observations AS (
                SELECT r.observed_at, 'publication-read' AS source,
                    (SELECT lot->'terms'->>'unitPriceMinor' FROM jsonb_array_elements(r.evidence) lot WHERE lot->>'inventoryId'=$2 LIMIT 1) AS minor,
                    NULL::text AS price
                FROM latest_read r WHERE r.observed_at>=$3
                UNION ALL
                SELECT s.observed_at, 'inventory-sweep',NULL::text,l.unit_price::text
                FROM latest_sweep s LEFT JOIN brickvault.sim_inventory_lots l ON l.sweep_id=s.sweep_id AND l.inventory_id=$2::bigint
                WHERE s.observed_at>=$3
                UNION ALL
                SELECT s.recorded_at,'binding-observation',NULL::text,l.unit_price::text
                FROM brickvault.sim_lot_bindings b JOIN brickvault.sim_inventory_lots l USING(sweep_id,inventory_id)
                JOIN brickvault.sim_inventory_scopes s ON s.sweep_id=l.sweep_id AND s.scope=l.scope WHERE b.id=$1
            )
            SELECT observed_at,source,minor,price FROM observations ORDER BY observed_at DESC,source LIMIT 1
            """, row => (At: row.GetDateTime(0), Source: row.GetString(1), Minor: Text(row, 2), Price: Text(row, 3)),
            token, binding.Id, binding.InventoryId, binding.EffectiveAt, Nullable(NpgsqlDbType.TimestampTz, binding.RetiredAt))).SingleOrDefault();
        if (result.Source is null) return null;
        int? minor = null;
        if (int.TryParse(result.Minor, NumberStyles.None, CultureInfo.InvariantCulture, out var recorded)) minor = recorded;
        else if (ReadPrice(result.Price, out var price) && price * 100m <= int.MaxValue && price * 100m == decimal.Truncate(price * 100m))
            minor = (int)(price * 100m);
        // Current simulator listing reads carry the qualified store currency. The offer's chosen currency is independent.
        return new(minor is int value ? Money("USD", value) : null, result.At, result.Source);
    }

    private static async Task<PricingConfirmation?> Confirmed(NpgsqlConnection connection, NpgsqlTransaction tx, Binding binding,
        CancellationToken token) => (await Rows(connection, tx, """
        SELECT intent_id,attempt_id,revision,confirmed_at,currency,unit_price_minor
        FROM brickvault.pricing_confirmed_prices WHERE binding_id=$1
        """, row => new PricingConfirmation(Money(row.GetString(4), row.GetInt32(5)), row.GetGuid(0), row.GetGuid(1),
            row.GetInt32(2), row.GetDateTime(3)), token, binding.Id)).SingleOrDefault();
}
