using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record BuyerReservationChange(Guid EventId, DateTime RecordedAt, string OrderId, int Revision,
    string InventoryId, Guid OfferId, int ReservedDelta, int OfferBackingDelta, int? SourceLineRevision);

internal sealed record BuyerReservationHistory(int ReservedQuantity, int ConvertedOfferQuantity,
    IReadOnlyList<BuyerReservationChange> Changes, string? NextAfter)
{
    // Allocation events store complete snapshots. Each contribution begins at the event and ends at
    // the next event for that order line, even when the next snapshot omits this position entirely.
    private const string ChangesSql = """
        WITH allocations AS (
            SELECT e.id,e.order_id,e.inventory_id,e.sequence_no,b.offer_id,a.quantity,a.from_offer_quantity
            FROM brickvault.sim_customer_demand_allocations a
            JOIN brickvault.sim_customer_demand_events e ON e.id=a.event_id
            JOIN brickvault.sim_lot_bindings b ON b.id=e.binding_id
            WHERE a.position_id=$1 AND ($2::uuid IS NULL OR b.offer_id=$2)
        ), changes AS (
            SELECT event_id,offer_id,sum(reserved)::integer AS reserved,sum(backed)::integer AS backed
            FROM (
                SELECT id AS event_id,offer_id,quantity AS reserved,-from_offer_quantity AS backed FROM allocations
                UNION ALL
                SELECT next.id,a.offer_id,-a.quantity,a.from_offer_quantity FROM allocations a
                CROSS JOIN LATERAL (SELECT e.id FROM brickvault.sim_customer_demand_events e
                    WHERE e.order_id=a.order_id AND e.inventory_id=a.inventory_id AND e.sequence_no>a.sequence_no
                    ORDER BY e.sequence_no LIMIT 1) next
            ) contributions GROUP BY event_id,offer_id HAVING sum(reserved)<>0 OR sum(backed)<>0
        )
        """;

    internal static async Task<BuyerReservationHistory?> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid positionId, Guid? offerId, string? after, int limit, bool supported, CancellationToken token)
    {
        var scope = positionId.ToString("N") + "." + (offerId?.ToString("N") ?? "all") + ".";
        (long Sequence, Guid Offer)? anchor = null;
        var offer = Nullable(NpgsqlDbType.Uuid, offerId);
        if (after is not null)
        {
            if (!after.StartsWith(scope, StringComparison.Ordinal) || after.Length != scope.Length+65 ||
                after[scope.Length+32]!='.' || !Guid.TryParseExact(after.Substring(scope.Length,32),"N",out var eventId) ||
                !Guid.TryParseExact(after[(scope.Length+33)..],"N",out var cursorOffer)) throw InvalidCursor();
            var anchors = await Rows(connection, tx, ChangesSql + "\n" + """
                SELECT e.sequence_no,c.offer_id FROM changes c JOIN brickvault.sim_customer_demand_events e ON e.id=c.event_id
                WHERE c.event_id=$3 AND c.offer_id=$4
                """, r => (r.GetInt64(0),r.GetGuid(1)), token, positionId, offer, eventId, cursorOffer);
            if (anchors.Count != 1) throw InvalidCursor();
            anchor = anchors[0];
        }
        var changes = await Rows(connection, tx, ChangesSql + "\n" + """
            SELECT e.id,e.recorded_at,e.order_id,e.revision,e.inventory_id,c.offer_id,c.reserved,c.backed,
                (SELECT r.revision FROM brickvault.sim_order_revisions r
                 WHERE r.order_id=e.order_id AND r.revision<=e.revision
                   AND r.evidence->'lines' @> jsonb_build_array(jsonb_build_object('inventoryId',e.inventory_id::text))
                 ORDER BY r.revision DESC LIMIT 1)
            FROM changes c JOIN brickvault.sim_customer_demand_events e ON e.id=c.event_id
            WHERE ($3::bigint IS NULL OR (e.sequence_no,c.offer_id)<($3,$4::uuid))
            ORDER BY e.sequence_no DESC,c.offer_id DESC LIMIT $5
            """, r => new BuyerReservationChange(r.GetGuid(0),r.GetDateTime(1),r.GetInt64(2).ToString(CultureInfo.InvariantCulture),
                r.GetInt32(3),r.GetInt64(4).ToString(CultureInfo.InvariantCulture),r.GetGuid(5),r.GetInt32(6),r.GetInt32(7),Optional<int>(r,8)),
            token, positionId, Nullable(NpgsqlDbType.Uuid, offerId), Nullable(NpgsqlDbType.Bigint,anchor?.Sequence),
            Nullable(NpgsqlDbType.Uuid,anchor?.Offer), limit+1);
        if (changes.Count == 0 && after is null) return null;
        if (!supported) throw new Fault(426,"buyer_reservation_client_upgrade_required",
            "Update Workbench to read buyer reservations and offer backing changes in stock history.");
        string? next = null;
        if (changes.Count > limit)
        {
            changes.RemoveAt(limit);
            next = scope + changes[^1].EventId.ToString("N") + "." + changes[^1].OfferId.ToString("N");
        }
        var totals = (await Rows(connection, tx, """
            SELECT COALESCE(sum(quantity),0)::integer,COALESCE(sum(from_offer_quantity),0)::integer
            FROM brickvault.current_buyer_reservations WHERE position_id=$1 AND ($2::uuid IS NULL OR offer_id=$2)
            """, r => (Reserved:r.GetInt32(0),Converted:r.GetInt32(1)), token, positionId, Nullable(NpgsqlDbType.Uuid, offerId))).Single();
        return new(totals.Reserved,totals.Converted,changes,next);
    }

    private static Fault InvalidCursor() => new(400,"invalid_buyer_history_cursor",
        "Use the buyer history continuation for this position and offer.");
}
