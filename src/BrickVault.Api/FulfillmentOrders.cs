using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed class FulfillmentOrders(NpgsqlDataSource db)
{
    private const string RowColumns = """
        order_id::text,revision,provider_status,address_state,pickup,work_review,shortage,work_action,shipping_method,payment_status
        """;
    // Show a proven opening allocation in the operator queue without changing
    // simulator demand, receipt allocations, parcel eligibility or shipping.
    private static async Task<string> OperatorQueue(NpgsqlConnection c, NpgsqlTransaction tx, CancellationToken token) =>
        !await OpeningPicks.Admitted(c, tx, token) ? "brickvault.fulfillment_work_queue" : """
        (
            SELECT q.order_id,q.revision,q.provider_status,q.address_state,q.pickup,q.shipping_method,q.payment_status,
                   q.terms,q.original_address,q.approved_address,q.review_id,q.contents_trusted,q.short_pick,
                   CASE WHEN (v.remote_order IS NOT NULL AND v.order_revision=q.revision) OR o.ready OR st.action IN ('opening-dispatch','opening-closed','opening-sent','opening-dispatch-review')
                        THEN 0 ELSE q.shortage END shortage,
                   CASE WHEN v.remote_order IS NOT NULL THEN 'opening-protected'
                        WHEN st.action='opening-dispatch-review' THEN st.action
                        WHEN o.ready AND o.pickable THEN 'opening-pick'
                        WHEN o.ready AND o.loose THEN 'opening-pack'
                        WHEN o.shipped AND NOT (o.remaining OR o.loose OR o.packed)
                            THEN coalesce(st.action,'opening-reconcile')
                        WHEN o.ready AND o.packed AND EXISTS (
                            SELECT FROM brickvault.opening_parcel_details p WHERE p.remote_order=q.order_id
                                AND p.handoff_id IS NULL AND p.document_id IS NOT NULL
                        ) THEN 'opening-handoff'
                        WHEN o.ready AND o.remaining AND NOT o.packed THEN 'opening-count-review'
                        WHEN o.ready THEN 'opening-packed'
                        WHEN o.packed THEN 'opening-unpack'
                        WHEN o.loose THEN 'opening-inspect'
                        WHEN o.ready IS FALSE THEN 'opening-review'
                        ELSE q.work_action END work_action,
                   CASE WHEN v.remote_order IS NOT NULL THEN false WHEN st.action='opening-dispatch' THEN true WHEN o.ready THEN o.pickable OR o.loose
                        WHEN o.ready IS FALSE THEN false ELSE q.work_ready END work_ready,
                   CASE WHEN v.remote_order IS NOT NULL THEN true WHEN st.action IN ('opening-dispatch','opening-closed') THEN false
                        WHEN o.ready THEN NOT (o.pickable OR o.loose) WHEN o.ready IS FALSE THEN true ELSE q.work_review END work_review
            FROM brickvault.fulfillment_work_queue q
            LEFT JOIN brickvault.opening_reservations v ON v.remote_order=q.order_id
            LEFT JOIN (
                SELECT remote_order,bool_and(ready) ready,bool_or(in_bin>0) remaining,
                       bool_or(in_bin>0 AND open_shortage_id IS NULL) pickable,
                       bool_or(loose>0) loose,bool_or(packed>0) packed,bool_or(shipped>0) shipped
                FROM brickvault.opening_pack_sources LEFT JOIN brickvault.opening_count_shortages USING(run_id,position_id)
                GROUP BY remote_order
            ) o ON o.remote_order=q.order_id
            LEFT JOIN brickvault.opening_dispatch_status st ON st.remote_order=q.order_id
                AND o.shipped AND (st.action='opening-dispatch-review' OR NOT (o.remaining OR o.loose OR o.packed))
        ) queue
        """;
    private static readonly IReadOnlyDictionary<string, string> Filters = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["all"] = "true", ["ready"] = "work_ready", ["review"] = "work_review", ["shortage"] = "(shortage>0 OR short_pick>0)",
        ["pickup"] = "pickup", ["closed"] = "work_action IN ('closed','opening-closed')"
    };
    private static string? Text(NpgsqlDataReader row, int i) => row.IsDBNull(i) ? null : row.GetString(i);
    private static T? Json<T>(NpgsqlDataReader row, int i) where T : class =>
        row.IsDBNull(i) ? null : JsonSerializer.Deserialize<T>(row.GetString(i), Wire.Json);
    private static long Id(string orderId) => OrderRevisions.ParseOrderId(orderId, out var id) ? id :
        throw new Fault(400, "invalid_order_id", "Choose a positive decimal order ID.");
    private static FulfillmentOrderRow Row(NpgsqlDataReader row) => new(row.GetString(0), Optional<int>(row, 1), Text(row, 2),
        row.GetString(3), row.GetBoolean(4), row.GetBoolean(5), row.GetInt64(6), row.GetString(7), Text(row, 8), Text(row, 9));

    internal async Task<FulfillmentQueue> Queue(string? filter, string? before, int? limit, CancellationToken token)
    {
        filter ??= "all";
        if (!Filters.TryGetValue(filter, out var predicate) || limit is < 1 or > 100)
            throw new Fault(400, "invalid_fulfillment_filter", "Choose a queue and a page size from 1 through 100.");
        long? cursor = before is null ? null : Id(before);
        var size = limit ?? 25;
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var queue = await OperatorQueue(connection, tx, token);
        var counts = (await Rows(connection, tx, $"""
            SELECT count(*)::integer,count(*) FILTER (WHERE {Filters["ready"]})::integer,
                count(*) FILTER (WHERE {Filters["review"]})::integer,count(*) FILTER (WHERE {Filters["shortage"]})::integer,
                count(*) FILTER (WHERE {Filters["pickup"]})::integer,count(*) FILTER (WHERE {Filters["closed"]})::integer
            FROM {queue}
            """, r => new FulfillmentQueueCounts(r.GetInt32(0), r.GetInt32(1), r.GetInt32(2), r.GetInt32(3), r.GetInt32(4), r.GetInt32(5)), token)).Single();
        var rows = await Rows(connection, tx, $"""
            SELECT {RowColumns} FROM {queue}
            WHERE ({predicate}) AND ($1::bigint IS NULL OR order_id<$1) ORDER BY order_id DESC LIMIT $2
            """, Row, token, Nullable(NpgsqlDbType.Bigint, cursor), size + 1);
        await tx.CommitAsync(token);
        var hasMore = rows.Count > size;
        if (hasMore) rows.RemoveAt(size);
        return new(filter, counts, rows, hasMore ? rows[^1].OrderId : null);
    }

    private sealed record Snapshot(FulfillmentOrderRow Order, FulfillmentTerms? Terms, FulfillmentAddress? Original,
        FulfillmentAddress? Approved, Guid? ReviewId, bool Trusted)
    {
        internal FulfillmentAddress? Effective => Order.AddressState switch {
            "approved" => Approved, "original" => Terms?.Address, _ => null
        };
    }

    private static async Task<Snapshot> Read(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, CancellationToken token) =>
        (await Rows(connection, tx, $"""
            SELECT {RowColumns},terms,original_address,approved_address,review_id,contents_trusted
            FROM {await OperatorQueue(connection, tx, token)} WHERE order_id=$1
            """, r => new Snapshot(Row(r), Json<FulfillmentTerms>(r, 10), Json<FulfillmentAddress>(r, 11),
                Json<FulfillmentAddress>(r, 12), Optional<Guid>(r, 13), r.GetBoolean(14)), token, orderId)).SingleOrDefault()
        ?? throw new Fault(404, "fulfillment_order_missing", "This order has no discovery or accepted contents.");

    internal static async Task<FulfillmentDestination> ShippingDestination(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, CancellationToken token)
    {
        var s = await Read(connection, tx, orderId, token);
        if (s.Order.Revision is not int revision || !s.Trusted || s.Order.Pickup || s.Effective is not { } address ||
            !address.Usable() || string.IsNullOrWhiteSpace(s.Terms?.ShippingMethod))
            throw new Fault(409, "shipping_destination_unverified", "Review the order contents, shipping method and destination before shipping.");
        return new(revision, s.Terms.ShippingMethod, address, s.ReviewId);
    }

    internal async Task<Receipt> ReviewAddress(FulfillmentAddressCommand command, Guid correlation, CancellationToken token)
    {
        var orderId = Id(command.OrderId);
        if (command.CommandId == Guid.Empty || command.Revision < 1 || command.ExpectedReviewId == Guid.Empty ||
            command.Reason is null || string.IsNullOrWhiteSpace(command.Reason) || command.Reason.Length > 500 ||
            command.Reason.Any(char.IsControl) || command.Action is not ("approve" or "correct") ||
            (command.Action == "approve" ? command.Address is not null : command.Address?.Usable() != true))
            throw new Fault(400, "invalid_address_review", "Choose a review action and provide a reason and complete destination as required.");
        var digest = LotOwnershipRules.Digest("fulfillment-address", command);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        await using (var guard = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,65)"))
            await guard.ExecuteNonQueryAsync(token);
        var s = await Read(connection, tx, orderId, token);
        if (!s.Trusted || s.Terms is null || s.Order.Revision != command.Revision || s.ReviewId != command.ExpectedReviewId)
            throw new Fault(409, "address_review_stale", "Order contents or its address decision changed. Refresh before reviewing.");
        var address = command.Action == "approve" ? s.Terms.Address : command.Address!;
        if (!address.Usable()) throw new Fault(409, "address_incomplete", "The source destination is incomplete. Record a verified correction.");
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.fulfillment_address_reviews(command_id,order_id,revision,sequence_no,action,address,reason)
            SELECT $1,$2,$3,coalesce(max(sequence_no),0)+1,$4,$5,$6 FROM brickvault.fulfillment_address_reviews WHERE order_id=$2
            """, command.CommandId, orderId, command.Revision, command.Action,
            Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(address, Wire.Json)), command.Reason.Trim());
        await insert.ExecuteNonQueryAsync(token);
        var receipt = new Receipt(command.CommandId, command.CommandId, command.Revision, "fulfillment-address", correlation);
        await CommandJournal.Append(connection, tx, receipt, digest, null, token);
        await tx.CommitAsync(token);
        return receipt;
    }

    internal async Task<FulfillmentOrderDetail> Detail(string orderId, string? before, CancellationToken token, bool finishedSupported = false)
    {
        var id = Id(orderId);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var snapshot = await Read(connection, tx, id, token);
        var revision = snapshot.Order.Revision.HasValue ? await OrderRevisions.Revision(connection, tx, id, snapshot.Order.Revision, token) : null;
        var currentReview = snapshot.ReviewId is Guid reviewId ? (await Rows(connection, tx, """
            SELECT command_id,revision,action,address,reason,recorded_at FROM brickvault.fulfillment_address_reviews WHERE command_id=$1
            """, r => new FulfillmentAddressReview(r.GetGuid(0), r.GetInt32(1), r.GetString(2), Json<FulfillmentAddress>(r, 3)!,
                r.GetString(4), r.GetDateTime(5)), token, reviewId)).Single() : null;
        var action = snapshot.Order.NextAction;
        // Keep original claims visible even when the latest order has different lines or was cancelled.
        List<OpeningReservation> opening = action.StartsWith("opening-", StringComparison.Ordinal)
            ? await Rows(connection, tx, """
                SELECT listing,sum(reserved)::integer,sum(in_bin)::integer,sum(loose)::integer,sum(packed)::integer,sum(shipped)::integer
                FROM brickvault.opening_pack_sources WHERE remote_order=$1 GROUP BY listing ORDER BY listing
                """, r => new OpeningReservation(r.GetString(0), r.GetInt32(1), r.GetInt32(2), r.GetInt32(3), r.GetInt32(4), r.GetInt32(5)), token, id)
            : [];
        var protection = action == "opening-protected"
            ? await OpeningReservations.Protection(connection, tx, id, token) : null;
        if (protection is not null)
            opening.Add(new(protection.InventoryId,protection.Quantity,protection.Quantity,0,0,0));
        var matched = action is "opening-pick" or "opening-pack" or "opening-packed" or "opening-handoff"
            or "opening-count-review" or "opening-dispatch" or "opening-sent" or "opening-closed" or "opening-dispatch-review";
        var lines = await Lines(connection, tx, id, revision, matched ? opening : [], finishedSupported, token);
        // Only unresolved lines and opening claims need a shared comparison.
        // Keep the receipt, reservation and shipping projections unchanged.
        IReadOnlyList<OpeningDemandReview> demand = !matched && (opening.Count > 0 ||
            (revision is not null && (lines.Any(l => l.Reason is not null) || !snapshot.Trusted ||
                action == "await-allocation" || revision.Status is "CANCELLED" or "CANCELED")))
            ? await OpeningDemandReviews.Read(connection, tx, revision, opening, token) : [];
        var choices = await OpeningReservations.Choices(connection, tx, id, demand, token);
        var (events, next) = await Timeline(connection, tx, id, before, token);
        await tx.CommitAsync(token);
        return new(snapshot.Order, snapshot.Terms, snapshot.Original, snapshot.Effective, currentReview, revision?.Cost, lines, opening, events, next, demand, choices, protection);
    }

    private static async Task<IReadOnlyList<FulfillmentOrderLine>> Lines(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, OrderRevision? revision, IReadOnlyList<OpeningReservation> matched, bool finishedSupported, CancellationToken token)
    {
        var open = await Rows(connection, tx, """
            SELECT inventory_id,allocated,shortfall,reason FROM brickvault.fulfillment_line_obligations WHERE order_id=$1
            """, r => (Id:r.GetInt64(0).ToString(CultureInfo.InvariantCulture), Reserved:r.GetInt32(1), Short:r.GetInt32(2), Reason:Text(r,3)), token, orderId);
        if (matched.Count > 0)
            open = matched.Select(r => (Id:r.InventoryId, r.Reserved, Short:0, Reason:(string?)null)).ToList();
        var byLot = open.ToDictionary(r => r.Id);
        var sources = (await Rows(connection, tx, """
            SELECT b.inventory_id,p.id,p.purchase_id,origin.delivery_id,p.location_id,p.location_code,b.quantity
            FROM brickvault.current_buyer_reservations b JOIN brickvault.placement_positions p ON p.id=b.position_id
            JOIN brickvault.placements origin ON origin.id=p.origin_placement_id
            WHERE b.order_id=$1 ORDER BY p.location_code,p.id
            """, r => (Id:r.GetInt64(0).ToString(CultureInfo.InvariantCulture), Position:new FulfillmentSourcePosition(
                r.GetGuid(1), r.GetGuid(2), r.GetGuid(3), r.GetGuid(4), r.GetString(5), r.GetInt32(6))), token, orderId)).ToLookup(r => r.Id,r=>r.Position);
        var finished = (await FinishedFulfillmentSource.Read(connection, tx, orderId, finishedSupported, token))
            .ToDictionary(source => source.InventoryId);
        var accepted = (revision?.Lines ?? []).ToDictionary(l => l.InventoryId);
        return accepted.Keys.Union(byLot.Keys).Select(id =>
        {
            var line = accepted.GetValueOrDefault(id);
            var demand = byLot.GetValueOrDefault(id);
            return new FulfillmentOrderLine(id,line?.ItemNumber,line?.ItemType,line?.ColorId,line?.Condition,line?.Completeness,line?.Description,line?.UnitPrice,line?.CurrencyCode,
                line?.Quantity ?? 0,demand.Reserved,demand.Short,demand.Reason,sources[id].ToList(),finished.GetValueOrDefault(id));
        }).ToList();
    }

    private static async Task<(List<FulfillmentOrderEvent>,string?)> Timeline(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, string? before, CancellationToken token)
    {
        // The cursor names an actual event on this order. It never trusts a client-supplied timestamp.
        Guid? cursor = null;
        string? kind = null;
        if (before is not null)
        {
            var parts = before.Split('.');
            if (parts.Length != 2 || parts[0] is not ("intake" or "address" or "demand" or "custody" or "document" or "dispatch" or "refund" or "closure") ||
                !Guid.TryParseExact(parts[1], "D", out var parsed)) throw InvalidCursor();
            (kind, cursor) = (parts[0], parsed);
        }
        const string history = """
            WITH history AS (
                SELECT r.id,'intake'::text kind,a.revision,coalesce(a.status,'pending') outcome,r.started_at recorded_at,
                    t.terms->'address' address,a.reason
                FROM brickvault.sim_order_read_requests r LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                LEFT JOIN brickvault.fulfillment_order_terms t ON t.request_id=r.id
                WHERE r.order_id=$1
                UNION ALL
                SELECT command_id,'address',revision,action,recorded_at,address,reason FROM brickvault.fulfillment_address_reviews WHERE order_id=$1
                UNION ALL
                SELECT id,'demand',revision,state,recorded_at,NULL,reason FROM brickvault.sim_customer_demand_events WHERE order_id=$1
                UNION ALL
                SELECT id,'demand',order_revision,'opening-reserved',recorded_at,NULL,NULL
                FROM brickvault.opening_reservations WHERE remote_order=$1
                UNION ALL
                SELECT id,'custody',order_revision,kind,recorded_at,NULL,reason FROM brickvault.fulfillment_events WHERE order_id=$1
                UNION ALL
                SELECT id,'custody',order_revision,'opening-' || action,recorded_at,NULL,NULL
                FROM brickvault.opening_pick_history WHERE remote_order=$1
                UNION ALL
                SELECT handoff_id,'custody',order_revision,'opening-handoff',handed_off_at,NULL,evidence
                FROM brickvault.opening_parcel_details WHERE remote_order=$1 AND handoff_id IS NOT NULL
                UNION ALL
                SELECT id,'document',revision,kind,issued_at,NULL,NULL FROM brickvault.fulfillment_shipping_documents WHERE order_id=$1
                UNION ALL
                SELECT e.event_id,'dispatch',NULL,s.kind || ' · ' || e.state,e.recorded_at,NULL,e.reason
                FROM brickvault.fulfillment_dispatch_events e JOIN brickvault.fulfillment_dispatch_steps s ON s.id=e.step_id
                JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id WHERE h.order_id=$1
                UNION ALL
                SELECT id,'refund',revision,status,recorded_at,NULL,evidence FROM brickvault.fulfillment_refund_reviews WHERE order_id=$1
                UNION ALL
                SELECT f.command_id,'closure',NULL,f.original_kind,a.occurred_at,NULL,f.inspection_reason
                FROM brickvault.fulfillment_command_closures f JOIN brickvault.audit a ON a.command_id=f.command_id WHERE f.order_id=$1
            )
            SELECT id,kind,revision,outcome,recorded_at,address,reason FROM history
            WHERE ($2::uuid IS NULL OR (recorded_at,id,kind)<=(SELECT recorded_at,id,kind FROM history WHERE id=$2 AND kind=$3))
            ORDER BY recorded_at DESC,id DESC,kind DESC LIMIT 42
            """;
        var events = await Rows(connection, tx, history, r => new FulfillmentOrderEvent(r.GetGuid(0),r.GetString(1),Optional<int>(r,2),
            r.GetString(3),r.GetDateTime(4),Json<FulfillmentAddress>(r,5),Text(r,6)), token, orderId,
            Nullable(NpgsqlDbType.Uuid,cursor), Nullable(NpgsqlDbType.Text,kind));
        if (cursor.HasValue)
        {
            if (events.Count==0 || events[0].Id!=cursor.Value) throw InvalidCursor();
            events.RemoveAt(0);
        }
        var more = events.Count>40;
        if (more) events.RemoveRange(40,events.Count-40);
        return (events,more ? events[^1].Kind + "." + events[^1].Id : null);
    }

    private static Fault InvalidCursor() => new(400,"invalid_fulfillment_history_cursor","Choose a timeline entry on this order.");
}
