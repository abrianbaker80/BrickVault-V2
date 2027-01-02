using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class CustomerDemand
{
    private static Task<List<Demand>> Demands(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, CancellationToken token) =>
        Rows(connection, tx, """
            SELECT d.id,d.inventory_id,d.binding_id,d.state,d.reason,d.required_quantity,d.protected_quantity,
                COALESCE((SELECT sum(quantity) FROM brickvault.sim_customer_demand_allocations WHERE event_id=d.id),0)::integer+d.finished_reserved::integer,d.revision,
                d.finished_binding_id,d.finished_reserved
            FROM brickvault.current_customer_demands d
            WHERE order_id=$1 ORDER BY inventory_id
            """, row => new Demand(row.GetGuid(0), row.GetInt64(1), Optional<Guid>(row, 2), row.GetString(3),
                row.IsDBNull(4) ? null : row.GetString(4), row.GetInt32(5), row.GetInt32(6), row.GetInt32(7), row.GetInt32(8),
                Optional<Guid>(row, 9), row.GetBoolean(10)), token, orderId);

    private static Task<List<Allocation>> Allocations(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token) =>
        Rows(connection, tx, """
            SELECT position_id,quantity,from_offer_quantity FROM brickvault.sim_customer_demand_allocations
            WHERE event_id=$1 ORDER BY position_id
            """, row => new Allocation(row.GetGuid(0), row.GetInt32(1), row.GetInt32(2)), token, id);

    private static async Task Append(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int revision, long inventoryId,
        Guid? bindingId, string state, string? reason, int quantity, int protectedQuantity, IEnumerable<Allocation> allocations, CancellationToken token,
        Guid? commandId = null, Guid? releaseId = null, Guid? finishedBinding = null, bool finishedReserved = false)
    {
        var id = Guid.NewGuid();
        var columns = commandId is null ? "" : ",command_id,hold_release_id";
        var values = commandId is null ? "" : ",$10,$11";
        object[] arguments = [id, orderId, revision, inventoryId, Nullable(NpgsqlDbType.Uuid, bindingId), state,
            Nullable(NpgsqlDbType.Text, reason), quantity, protectedQuantity];
        if (commandId is Guid command && releaseId is Guid release) arguments = [.. arguments, command, release];
        if (finishedBinding is Guid finished)
        {
            if (bindingId is not null || commandId is not null || releaseId is not null || allocations.Any())
                throw new InvalidOperationException("A finished reservation cannot consume receipt stock.");
            columns = ",finished_binding_id,finished_reserved";
            values = ",$10,$11";
            arguments = [.. arguments, finished, finishedReserved];
        }
        await using (var add = Query(connection, tx, $"""
            INSERT INTO brickvault.sim_customer_demand_events(id,sequence_no,order_id,revision,inventory_id,binding_id,state,reason,required_quantity,protected_quantity{columns})
            SELECT $1,COALESCE(max(sequence_no),0)+1,$2,$3,$4,$5,$6,$7,$8,$9{values} FROM brickvault.sim_customer_demand_events
            """, arguments))
            await add.ExecuteNonQueryAsync(token);
        var reserve = allocations.ToArray();
        if (reserve.Length == 0) return;
        await using var backing = Query(connection, tx, """
            INSERT INTO brickvault.sim_customer_demand_allocations(event_id,position_id,quantity,from_offer_quantity)
            SELECT $1,position,quantity,converted FROM unnest($2::uuid[],$3::integer[],$4::integer[]) AS source(position,quantity,converted)
            """, id, reserve.Select(line => line.PositionId).ToArray(), reserve.Select(line => line.Quantity).ToArray(),
            reserve.Select(line => line.FromOffer).ToArray());
        await backing.ExecuteNonQueryAsync(token);
    }

    private static DemandProject? ProjectForHold(NpgsqlDataReader row, int index) => row.IsDBNull(index) ? null :
        new(row.GetGuid(index), row.GetInt32(index + 1), row.GetString(index + 2), row.GetInt32(index + 3), row.GetString(index + 4));

    // The order collector needs only aggregate commitments. Project history is private to the operator API.
    private static Task<List<Supply>> SupplyBalances(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, long inventoryId,
        Guid bindingId, CancellationToken token) => Rows(connection, tx, """
            WITH binding AS (SELECT offer_id,offer_evidence FROM brickvault.sim_lot_bindings WHERE id=$3), candidates AS (
                SELECT (entry->>'positionId')::uuid id FROM binding
                    CROSS JOIN LATERAL jsonb_array_elements(offer_evidence->'backing') AS entries(entry)
                UNION SELECT b.placement_id FROM binding JOIN brickvault.current_offer_backing b USING (offer_id)
                UNION SELECT r.position_id FROM binding JOIN brickvault.current_buyer_reservations r USING (offer_id)
            )
            SELECT p.id,p.purchase_id,p.delivery_id,p.location_id,l.code,p.quantity,w.counted_quantity,
                COALESCE(seller.quantity,0),COALESCE(our.quantity,0),COALESCE(buyers.quantity,0),s.id,w.id,buy.revision,
                COALESCE(other_offers.quantity,0)::integer,COALESCE(q.quantity,0),COALESCE(held.quantity,0)::integer,
                p.catalog_id=o.catalog_id AND p.catalog_revision=o.catalog_revision AND c.revision=o.catalog_revision AND
                    c.integration_eligible AND sc.set_contents IS NOT DISTINCT FROM o.set_contents AS verified
            FROM binding CROSS JOIN candidates pick
            JOIN brickvault.current_placement_stock p ON p.id=pick.id JOIN brickvault.locations l ON l.id=p.location_id
            JOIN brickvault.purchases buy ON buy.id=p.purchase_id JOIN brickvault.offers o ON o.id=binding.offer_id
            JOIN brickvault.financial_receipt_fifo receipt ON receipt.delivery_id=p.delivery_id
            JOIN brickvault.catalog c ON c.id=o.catalog_id
            LEFT JOIN brickvault.position_set_contents sc ON sc.position_id=p.id
            LEFT JOIN brickvault.current_position_quarantine q ON q.position_id=p.id
            LEFT JOIN brickvault.current_buyer_reservation_totals buyers ON buyers.position_id=p.id
            LEFT JOIN brickvault.current_buyer_reservations our ON our.position_id=p.id AND our.order_id=$1 AND our.inventory_id=$2
            LEFT JOIN brickvault.current_offer_backing seller ON seller.offer_id=o.id AND seller.placement_id=p.id
            LEFT JOIN brickvault.stock_shortage_cases s ON s.position_id=p.id AND s.resolved_by_command_id IS NULL
            LEFT JOIN LATERAL (SELECT n.id,n.counted_quantity FROM brickvault.stock_count_observations n
                WHERE n.position_id=p.id AND s.id IS NOT NULL ORDER BY n.expected_purchase_revision DESC LIMIT 1) w ON true
            LEFT JOIN LATERAL (SELECT sum(h.remaining_quantity) quantity FROM brickvault.current_build_holds h WHERE h.position_id=p.id) held ON true
            LEFT JOIN LATERAL (SELECT sum(b.quantity) quantity FROM brickvault.current_offer_backing b
                WHERE b.placement_id=p.id AND b.offer_id<>o.id) other_offers ON true
            ORDER BY receipt.acquired_at,p.delivery_id,p.id
            """, row => new Supply(new(row.GetGuid(0), row.GetGuid(1), row.GetGuid(2), row.GetGuid(3), row.GetString(4), row.GetInt32(5),
                Optional<int>(row, 6), row.GetInt32(7), row.GetInt32(8), row.GetInt32(9), Optional<Guid>(row, 10), Optional<Guid>(row, 11), []),
                row.GetInt32(12), CapacityRoom(row.GetInt32(5), Optional<int>(row, 6), row.GetInt32(9), row.GetInt32(13),
                    row.GetInt32(14), row.GetInt32(15)), row.GetBoolean(16)), token, orderId, inventoryId, bindingId);

    private static async Task<List<Supply>> Supplies(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, long inventoryId,
        Guid bindingId, CancellationToken token)
    {
        var basic = await SupplyBalances(connection, tx, orderId, inventoryId, bindingId, token);
        if (basic.Count == 0) return basic;
        var holds = (await Rows(connection, tx, """
            SELECT h.position_id,h.id,h.purpose,h.remaining_quantity,link.project_id,link.project_revision,h.purpose,plan.revision,plan.name
            FROM brickvault.current_build_holds h JOIN brickvault.stock_build_holds link ON link.id=h.id
            LEFT JOIN LATERAL (SELECT revision,name FROM brickvault.build_project_revisions
                WHERE project_id=link.project_id ORDER BY revision DESC LIMIT 1) plan ON true
            WHERE h.position_id=ANY($1::uuid[]) AND h.remaining_quantity>0 ORDER BY h.position_id,h.expected_purchase_revision,h.id
            """, row => (Position: row.GetGuid(0), Hold: new CustomerDemandHold(row.GetGuid(1), row.GetString(2), row.GetInt32(3),
                Project: ProjectForHold(row, 4))),
            token, basic.Select(supply => supply.Position.PositionId).ToArray())).ToLookup(row => row.Position, row => row.Hold);
        return basic.Select(supply => supply with
        {
            Position = supply.Position with { ProjectHolds = holds[supply.Position.PositionId].ToArray() }
        }).ToList();
    }

    private static async Task<CustomerDemandLine> ReadLine(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId,
        OrderRevision order, Demand demand, int? sourceLineRevision, bool trusted, CancellationToken token, bool projectHolds = true)
    {
        var allocations = await Allocations(connection, tx, demand.Id, token);
        var coverage = await FulfillmentCoverage(connection, tx, orderId, demand.InventoryId, token);
        var backed = allocations.Sum(line => line.Quantity) + coverage.Active + (demand.FinishedReserved ? 1 : 0);
        var shortfall = Math.Max(0, demand.Quantity - backed - coverage.Shipped);
        var supplies = demand.BindingId is Guid binding ? await Supplies(connection, tx, orderId, demand.InventoryId, binding, token) : [];
        Guid? offerId = null;
        if (demand.BindingId is Guid bindingId)
        {
            await using var reference = Query(connection, tx, "SELECT offer_id FROM brickvault.sim_lot_bindings WHERE id=$1", bindingId);
            offerId = await reference.ExecuteScalarAsync(token) as Guid?;
        }
        FinishedDemandPosition? finished = null;
        if (demand.FinishedBinding is Guid finishedId)
        {
            var row = (await Rows(connection, tx, """
                SELECT b.offer_id,b.position_id,o.location_id,l.code,o.review_required,t.tote_code,t.parcel_label,f.reason,s.pack_id IS NOT NULL
                FROM brickvault.finished_ownership_events b
                JOIN brickvault.current_project_outputs o ON o.command_id=b.position_id
                JOIN brickvault.locations l ON l.id=o.location_id
                LEFT JOIN brickvault.finished_shipments s ON s.position_id=b.position_id
                LEFT JOIN brickvault.finished_totes t ON t.position_id=b.position_id AND t.order_id=$2
                LEFT JOIN brickvault.fulfillment_line_obligations f ON f.order_id=$2 AND f.inventory_id=b.inventory_id
                WHERE b.command_id=$1
                """, r => (Offer: r.GetGuid(0), Position: new FinishedDemandPosition(r.GetGuid(1), r.GetGuid(2),
                    r.GetString(3), demand.FinishedReserved, r.IsDBNull(5) ? null : r.GetString(5),
                    r.IsDBNull(6) ? null : r.GetString(6)), Review: r.GetBoolean(4), Action: r.IsDBNull(7) ? null : r.GetString(7), Shipped: r.GetBoolean(8)),
                token, finishedId, orderId)).Single();
            // A held return changes the physical action before the next order
            // read. Show the same action as fulfillment without changing intake.
            if (demand.FinishedReserved && row.Action is "finished_inspection_required" or "finished_order_recheck_required")
                demand = demand with { State = "review", Reason = row.Action };
            // A returned build now belongs to a separate physical inspection.
            // The original handoff already spent the reservation, even while
            // the last accepted order revision still says PAID.
            else if (!row.Shipped && row.Review && demand.State == "active")
                demand = demand with { State = "review", Reason = "finished_inspection_required" };
            offerId = row.Offer;
            finished = row.Shipped ? null : row.Position;
        }
        var id = DecimalId(demand.InventoryId);
        var canRelease = trusted && demand.State == "active" && demand.Revision == order.Revision && shortfall > 0;
        var positions = supplies.Select(supply => supply.Position with { ProjectHolds = supply.Position.ProjectHolds.Select(hold =>
            hold with
            {
                Project = projectHolds ? hold.Project : null,
                MinimumReleaseQuantity = canRelease && supply.Verified && (projectHolds || hold.Project is null)
                    ? MinimumRelease(supply.Room, hold.RemainingQuantity) : null
            }).ToArray() }).ToArray();
        var selection = positions.Any(position => position.ProjectHolds.Any(hold => hold.MinimumReleaseQuantity is not null))
            ? Convert.ToHexString(LotOwnershipRules.Digest(ReleaseScope, new { demand, order.RequestId, supplies })) : null;
        await using var intake = Query(connection, tx, """
            SELECT id FROM brickvault.sim_customer_demand_events WHERE order_id=$1 AND inventory_id=$2
              AND command_id IS NULL ORDER BY sequence_no LIMIT 1
            """, orderId, demand.InventoryId);
        var intakeId = await intake.ExecuteScalarAsync(token) as Guid?;
        return new(id, sourceLineRevision, demand.Quantity, demand.State, demand.Reason, demand.BindingId ?? demand.FinishedBinding, offerId, demand.ProtectedQuantity, backed, shortfall,
            positions, selection, await LastHoldRelease(connection, tx, orderId, demand.InventoryId, token, projectHolds),
            demand.Id, intakeId, coverage.Shipped == 0 ? null : coverage.Shipped, finished);
    }

    private static async Task<CustomerDemandHoldRelease?> LastHoldRelease(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, long inventoryId, CancellationToken token, bool projectHolds) => (await Rows(connection, tx, """
        SELECT event.command_id,r.hold_id,r.id,event.id,r.quantity,COALESCE(current_a.quantity,0)-COALESCE(prior_a.quantity,0),h.position_id,event.recorded_at,
            h.project_id,h.project_revision,h.purpose,plan.revision,plan.name,event.reviewed_project_revision,reviewed.name
        FROM brickvault.sim_customer_demand_events event JOIN brickvault.stock_build_hold_releases r ON r.id=event.hold_release_id
        JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
        LEFT JOIN brickvault.build_project_revisions reviewed
            ON reviewed.project_id=h.project_id AND reviewed.revision=event.reviewed_project_revision
        LEFT JOIN LATERAL (SELECT revision,name FROM brickvault.build_project_revisions
            WHERE project_id=h.project_id ORDER BY revision DESC LIMIT 1) plan ON true
        LEFT JOIN brickvault.sim_customer_demand_allocations current_a ON current_a.event_id=event.id AND current_a.position_id=h.position_id
        LEFT JOIN LATERAL (SELECT old.id FROM brickvault.sim_customer_demand_events old WHERE old.order_id=event.order_id
            AND old.inventory_id=event.inventory_id AND old.sequence_no<event.sequence_no ORDER BY old.sequence_no DESC LIMIT 1) prior ON true
        LEFT JOIN brickvault.sim_customer_demand_allocations prior_a ON prior_a.event_id=prior.id AND prior_a.position_id=h.position_id
        WHERE event.order_id=$1 AND event.inventory_id=$2 ORDER BY event.sequence_no DESC LIMIT 1
        """, row => new CustomerDemandHoldRelease(row.GetGuid(0), row.GetGuid(1), row.GetGuid(2), row.GetGuid(3),
            row.GetInt32(4), row.GetInt32(5), row.GetGuid(6), row.GetDateTime(7), projectHolds ? ProjectForHold(row, 8) : null,
            projectHolds && !row.IsDBNull(13) ? new DemandProjectReview(row.GetInt32(13), row.GetString(14)) : null),
        token, orderId, inventoryId)).SingleOrDefault();

    internal static async Task<bool> Trusted(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, CancellationToken token)
    {
        await using var cmd = Query(connection, tx, """
            SELECT a.status IN ('accepted','unchanged') FROM brickvault.sim_order_read_requests r
            LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
            WHERE r.order_id=$1 AND a.status IS DISTINCT FROM 'stale' ORDER BY r.sequence_no DESC LIMIT 1
            """, orderId);
        return await cmd.ExecuteScalarAsync(token) is true;
    }

    private static async Task<int?> FirstUncertainRevision(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId,
        int revision, CancellationToken token)
    {
        await using var cmd = Query(connection, tx, """
            SELECT min(r.revision) FROM brickvault.sim_order_revisions r
            WHERE r.order_id=$1 AND r.revision<=$2 AND r.status<>ALL($3::text[])
                AND NOT (r.status='SHIPPED' AND EXISTS(SELECT FROM brickvault.fulfillment_shipped_revisions p
                    WHERE p.order_id=r.order_id AND p.revision=r.revision))
            """, orderId, revision, SafeCustodyStatuses);
        return await cmd.ExecuteScalarAsync(token) as int?;
    }

    private static async Task<Dictionary<long, int>> HistoricalLines(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, int revision, int start, CancellationToken token) => (await Rows(connection, tx, """
        SELECT DISTINCT ON ((item->>'inventoryId')::bigint) (item->>'inventoryId')::bigint,(item->>'quantity')::integer
        FROM brickvault.sim_order_revisions r CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') AS lines(item)
        WHERE r.order_id=$1 AND r.revision>=$3 AND r.revision<$2 AND r.status<>'CANCELLED'
        ORDER BY (item->>'inventoryId')::bigint,r.revision DESC
        """, row => (Lot: row.GetInt64(0), Quantity: row.GetInt32(1)), token, orderId, revision, start)).ToDictionary(row => row.Lot, row => row.Quantity);

    private static async Task<Dictionary<string, int>> LatestLineRevisions(NpgsqlConnection connection, NpgsqlTransaction tx,
        long orderId, int revision, string[] inventoryIds, CancellationToken token) => (await Rows(connection, tx, """
        SELECT item->>'inventoryId',max(r.revision)
        FROM brickvault.sim_order_revisions r CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') AS lines(item)
        WHERE r.order_id=$1 AND r.revision<$2 AND item->>'inventoryId'=ANY($3::text[])
        GROUP BY item->>'inventoryId'
        """, row => (Lot: row.GetString(0), Revision: row.GetInt32(1)), token, orderId, revision, inventoryIds))
        .ToDictionary(row => row.Lot, row => row.Revision);

    internal static async Task<bool> NeedsRevalidation(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int revision,
        CancellationToken token)
    {
        await using var cmd = Query(connection, tx, """
            SELECT NOT EXISTS (SELECT 1 FROM brickvault.sim_customer_demand_frontiers WHERE order_id=$1 AND revision=$2)
                OR EXISTS (SELECT 1 FROM brickvault.current_customer_demands WHERE order_id=$1 AND revision=$2 AND reason='order_read_unverified')
                -- An unchanged trusted read can re-evaluate a pre-upgrade line, a
                -- completed reinspection or a waiting buyer whose unit became free.
                OR EXISTS (SELECT FROM brickvault.current_customer_demands d
                    JOIN brickvault.finished_order_sources s ON s.inventory_id=d.inventory_id
                    WHERE d.order_id=$1 AND d.revision=$2 AND s.usable AND s.shipped_order_id IS NULL AND
                      (d.reason IN ('no_historical_binding','amendment_time_unverified','finished_inspection_required') OR
                       (d.reason='finished_restore_required' AND NOT EXISTS (SELECT FROM brickvault.picked_finished_claims t
                         WHERE t.order_id=d.order_id AND t.inventory_id=d.inventory_id)) OR
                       (d.state='active' AND d.finished_binding_id=s.binding_id AND NOT d.finished_reserved
                         AND NOT EXISTS (SELECT FROM brickvault.current_finished_buyers b WHERE b.position_id=s.position_id))))
            """, orderId, revision);
        return await cmd.ExecuteScalarAsync(token) is true;
    }
}
