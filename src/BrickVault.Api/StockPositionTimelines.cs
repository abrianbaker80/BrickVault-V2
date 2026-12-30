using System.Data;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record StockPositionTimelineEvent(string Kind, Guid Id, Guid CommandId, Guid CorrelationId,
    int PurchaseRevision, DateTime? OccurredAt, int Quantity, int PhysicalDelta, int ReservedDelta, int OfferBackedDelta, Guid LocationId,
    string? LocationCodeAtEvent, string? Reason, Guid? RelatedPositionId, Guid? RelatedLocationId,
    string? RelatedLocationCode, Guid? ObservationId, Guid? CaseId, Guid? PostingId, Guid? HoldId, string? HoldPurpose,
    Guid? OfferId, int? LedgerQuantityAtWitness,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? QuarantineDelta = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? TransformationId = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? FulfillmentOrderId = null);
internal sealed record StockPositionTimeline(string Scope, DateTime AsOf, bool Complete, bool HasUndatedEvents, Guid PositionId,
    Guid PurchaseId, Guid OriginPlacementId, Guid DeliveryId, LocationRow Location,
    string? NextAfter, IReadOnlyList<StockPositionTimelineEvent> Events, StockRegisterRow Position,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] BuyerReservationHistory? BuyerHistory = null);

internal sealed record StockTimelineAtPosition(Guid PositionId, StockPositionTimelineEvent Event);

internal sealed class StockPositionTimelines(NpgsqlDataSource db)
{
    // The source branches select historical records at a single position, including depleted positions.
    // Only a movement introduces stock into a transfer-created position.
    internal static string ScopedEvents(bool lot) => $$"""
        WITH scope_positions AS ({{(lot
            ? "SELECT p.id FROM brickvault.placement_positions p JOIN brickvault.placements o ON o.id=p.origin_placement_id WHERE o.delivery_id=$1"
            : "SELECT id FROM brickvault.placement_positions WHERE id=$1")}}),
        facts(position_id,kind,id,command_id,evidence_time,quantity,physical_delta,reserved_delta,initial_backing,
            location_id,location_code,reason,related_position_id,related_location_id,related_location_code,
            observation_id,case_id,posting_id,hold_id,hold_purpose,offer_id,ledger_at_witness) AS (
            SELECT p.id,'putaway',p.id,p.command_id,NULL::timestamptz,p.quantity,p.quantity,0,0,
                p.location_id,p.location_code,NULL::text,NULL::uuid,NULL::uuid,NULL::text,
                NULL::uuid,NULL::uuid,NULL::uuid,NULL::uuid,NULL::text,NULL::uuid,NULL::integer
            FROM brickvault.placements p JOIN scope_positions s ON s.id=p.id
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.stock_part_out_outputs o WHERE o.position_id=p.id)

            UNION ALL
            SELECT i.source_position_id,'figure-input',i.id,i.command_id,NULL,i.quantity,-i.quantity,0,0,
                i.source_location_id,i.source_location_code,'Repair '||d.reference,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.figure_inputs i JOIN scope_positions s ON s.id=i.source_position_id
            JOIN brickvault.figure_repairs f ON f.id=i.repair_id JOIN brickvault.deliveries d ON d.id=f.bag_delivery_id

            UNION ALL
            SELECT t.source_position_id,'part-out',t.id,t.command_id,NULL,t.quantity,-t.quantity,0,0,
                t.source_location_id,t.source_location_code,t.reason,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.stock_part_outs t JOIN scope_positions s ON s.id=t.source_position_id

            UNION ALL
            SELECT o.position_id,'part-out-output',o.delivery_id,o.child_command_id,NULL,o.quantity,o.quantity,0,0,
                o.location_id,o.location_code,t.reason,t.source_position_id,t.source_location_id,t.source_location_code,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.stock_part_out_outputs o JOIN scope_positions s ON s.id=o.position_id
            JOIN brickvault.stock_part_outs t ON t.id=o.part_out_id

            UNION ALL
            SELECT s.id,CASE WHEN t.id=s.id THEN 'transfer-in' ELSE 'transfer-out' END,t.id,t.command_id,NULL,
                t.quantity,CASE WHEN t.id=s.id THEN t.quantity ELSE -t.quantity END,0,0,
                CASE WHEN t.id=s.id THEN t.destination_location_id ELSE t.source_location_id END,
                CASE WHEN t.id=s.id THEN t.destination_location_code ELSE t.source_location_code END,t.reason,
                CASE WHEN t.id=s.id THEN t.source_position_id ELSE t.id END,
                CASE WHEN t.id=s.id THEN t.source_location_id ELSE t.destination_location_id END,
                CASE WHEN t.id=s.id THEN t.source_location_code ELSE t.destination_location_code END,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.placement_transfers t JOIN scope_positions s
                ON t.source_position_id=s.id {{(lot ? "" : "OR t.id=s.id")}}

            UNION ALL
            SELECT n.position_id,'count',n.id,n.command_id,n.observed_at,n.counted_quantity,0,0,0,
                n.location_id,n.location_code,n.reason,NULL,NULL,NULL,n.id,NULL,NULL,NULL,NULL,NULL,n.ledger_quantity
            FROM brickvault.stock_count_observations n
            JOIN scope_positions s ON s.id=n.position_id

            UNION ALL
            SELECT h.position_id,'hold',h.id,h.command_id,NULL,h.quantity,0,h.quantity,0,
                h.location_id,h.location_code,h.reason,NULL,NULL,NULL,NULL,NULL,NULL,h.id,h.purpose,NULL,NULL
            FROM brickvault.stock_build_holds h JOIN scope_positions s ON s.id=h.position_id

            UNION ALL
            SELECT h.position_id,'hold-release',r.id,r.command_id,NULL,r.quantity,-COALESCE(used.quantity,0),-r.quantity,0,
                h.location_id,used.location_code,r.reason,NULL,NULL,NULL,r.expected_observation_id,r.shortage_id,NULL,h.id,h.purpose,NULL,NULL
            FROM brickvault.stock_build_holds h JOIN brickvault.stock_build_hold_releases r ON r.hold_id=h.id
            LEFT JOIN brickvault.project_consumption_inputs used ON used.release_id=r.id
            JOIN scope_positions s ON s.id=h.position_id

            UNION ALL
            SELECT s.id,'set-inspection',i.id,i.command_id,NULL,i.quantity,
                CASE WHEN i.source_position_id=i.result_position_id THEN 0 WHEN s.id=i.source_position_id THEN -i.quantity ELSE i.quantity END,0,0,
                i.location_id,i.location_code,i.reason,
                CASE WHEN i.source_position_id=i.result_position_id THEN NULL WHEN s.id=i.source_position_id THEN i.result_position_id ELSE i.source_position_id END,
                NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.set_position_inspections i JOIN scope_positions s ON s.id=i.source_position_id OR s.id=i.result_position_id

            UNION ALL
            SELECT q.position_id,'quarantine',q.id,q.command_id,NULL,q.quantity,0,0,0,
                q.location_id,q.location_code,q.reason,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.stock_quarantines q JOIN scope_positions s ON s.id=q.position_id
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.stock_loss_recoveries r WHERE r.id=q.id AND r.command_id=q.command_id)
              AND NOT EXISTS (SELECT 1 FROM brickvault.stock_part_out_outputs o WHERE o.position_id=q.id AND o.child_command_id=q.command_id)

            UNION ALL
            SELECT r.position_id,'quarantine-release',r.id,r.command_id,NULL,r.quantity,0,0,0,
                r.location_id,r.location_code,r.reason,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM brickvault.stock_quarantine_releases r JOIN scope_positions s ON s.id=r.position_id

            UNION ALL
            SELECT c.position_id,'shortage-closure',c.id,c.command_id,NULL,c.ledger_quantity,0,0,0,
                c.location_id,c.location_code,c.reason,NULL,NULL,NULL,c.observation_id,c.case_id,NULL,NULL,NULL,NULL,c.ledger_quantity
            FROM brickvault.stock_shortage_closures c JOIN scope_positions s ON s.id=c.position_id

            UNION ALL
            SELECT s.id,'stock-loss-recovery',r.id,r.command_id,NULL,r.saleable_quantity+r.quarantine_quantity,
                CASE WHEN s.id=r.result_position_id THEN r.saleable_quantity+r.quarantine_quantity ELSE 0 END,0,0,
                r.location_id,r.location_code,r.reason,CASE WHEN r.result_position_id=r.position_id THEN NULL
                    WHEN s.id=r.position_id THEN r.result_position_id ELSE r.position_id END,NULL,NULL,NULL,l.case_id,r.loss_id,NULL,NULL,NULL,NULL
            FROM brickvault.stock_loss_recoveries r JOIN scope_positions s ON s.id=r.position_id OR s.id=r.result_position_id
            JOIN brickvault.stock_loss_postings l ON l.id=r.loss_id

            UNION ALL
            SELECT l.position_id,'stock-loss',l.id,l.command_id,NULL,l.lost_quantity,-l.lost_quantity,0,0,
                l.location_id,l.location_code,l.reason,NULL,NULL,NULL,l.observation_id,l.case_id,l.id,NULL,NULL,NULL,NULL
            FROM brickvault.stock_loss_postings l JOIN scope_positions s ON s.id=l.position_id

            UNION ALL
            SELECT w.position_id,'offer-withdrawal',w.id,w.command_id,NULL,w.quantity,0,0,-w.quantity,
                w.location_id,w.location_code,w.reason,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,w.offer_id,NULL
            FROM brickvault.draft_backing_withdrawals w JOIN scope_positions s ON s.id=w.position_id

            UNION ALL
            SELECT s.id,'fulfillment-'||e.kind,e.id,e.command_id,e.recorded_at,sum(m.quantity)::integer,
                sum(CASE WHEN m.from_state='bin' THEN -m.quantity WHEN m.to_state IN ('bin','quarantine')
                    AND m.from_state<>'quarantine' THEN m.quantity ELSE 0 END)::integer,0,0,
                p.location_id,e.bin_code,e.reason,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL
            FROM scope_positions s JOIN brickvault.fulfillment_movements m ON coalesce(m.returned_position_id,m.position_id)=s.id
            JOIN brickvault.fulfillment_events e ON e.id=m.event_id AND e.kind IN ('pick','recover','return','inspect','handoff')
            JOIN brickvault.placement_positions p ON p.id=s.id GROUP BY s.id,p.location_id,e.id

            UNION ALL
            SELECT b.placement_id,'offer-backing',o.id,o.command_id,NULL,b.quantity,0,0,b.quantity,
                p.location_id,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,o.id,NULL
            FROM brickvault.offer_backing b JOIN brickvault.offers o ON o.id=b.offer_id
            JOIN brickvault.placement_positions p ON p.id=b.placement_id
            JOIN scope_positions s ON s.id=b.placement_id
        ), events AS (
            SELECT f.*,COALESCE(custody.revision,origin.purchase_revision,c.revision) AS purchase_revision,c.correlation_id,COALESCE(f.evidence_time,a.occurred_at) AS occurred_at
            FROM facts f JOIN brickvault.commands c ON c.command_id=f.command_id
            LEFT JOIN brickvault.offer_backing origin ON f.kind='offer-backing'
                AND origin.offer_id=f.offer_id AND origin.placement_id=f.position_id
            LEFT JOIN brickvault.placement_positions p ON p.id=f.position_id
            LEFT JOIN brickvault.fulfillment_bin_revisions custody ON f.kind LIKE 'fulfillment-%' AND custody.event_id=f.id AND custody.purchase_id=p.purchase_id
            LEFT JOIN brickvault.audit a ON a.command_id=f.command_id
        )
        """;

    public async Task<StockPositionTimeline> Read(Guid positionId, string? after, int limit, CancellationToken token, bool withdrawals = false, bool quarantine = false, bool closures = false, bool recoveries = false, bool partOuts = false, bool buyerHistory = false, string? buyerAfter = null, bool finishedStock = false)
    {
        if (limit is < 1 or > 100)
            throw new Fault(400, "invalid_timeline_page", "Choose a timeline page size between 1 and 100.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await using (var readOnly = Query(connection, tx, "SET TRANSACTION READ ONLY"))
            await readOnly.ExecuteNonQueryAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (!finishedStock) await FinishedStock.RequireLegacyHistory(connection, tx, positionId, false, token);

        var positions = await Rows(connection, tx, "SELECT " + PositionRows.RegisterSelect + "\n" +
            PositionRows.RegisterFrom + "\nWHERE p.id=$1", r => PositionRows.ReadRegister(r, quarantine), token, positionId);
        var position = positions.SingleOrDefault() ??
            throw new Fault(404, "unknown_position", "No stock position has that identifier.");
        var metadata = (await Rows(connection, tx, ScopedEvents(false) + "\n" + """
            SELECT transaction_timestamp(),EXISTS (SELECT 1 FROM events WHERE occurred_at IS NULL),
                EXISTS (SELECT 1 FROM events WHERE kind IN ('quarantine','quarantine-release')),
                EXISTS (SELECT 1 FROM events WHERE kind='offer-withdrawal'),
                EXISTS (SELECT 1 FROM events WHERE kind='shortage-closure'),
                EXISTS (SELECT 1 FROM events WHERE kind='stock-loss-recovery'),
                EXISTS (SELECT 1 FROM events WHERE kind IN ('part-out','part-out-output','figure-input'))
                    OR EXISTS (SELECT 1 FROM brickvault.delivery_part_out_balances
                        WHERE delivery_id=$2 AND parent_transformation_id IS NOT NULL)
            """, r => (AsOf: r.GetDateTime(0), HasUndatedEvents: r.GetBoolean(1), HasQuarantine: r.GetBoolean(2), HasWithdrawals: r.GetBoolean(3), HasClosures: r.GetBoolean(4), HasRecoveries: r.GetBoolean(5), HasPartOuts: r.GetBoolean(6)), token, positionId, position.Layer.DeliveryId)).Single();
        if (!quarantine && metadata.HasQuarantine) throw StockQuarantines.Upgrade();
        if (!withdrawals && metadata.HasWithdrawals) throw DraftBackingWithdrawals.Upgrade();
        if (!closures && metadata.HasClosures) throw StockShortageClosures.Upgrade();
        if (!recoveries && metadata.HasRecoveries) throw StockLossRecoveries.Upgrade();
        if (!partOuts && metadata.HasPartOuts) throw LayerPartOut.Upgrade();

        var cursor = await Cursor(connection, tx, positionId, after, token);
        var rows = await ReadEvents(connection, tx, positionId, false, cursor?.Revision, cursor?.Kind, cursor?.Id,
            cursor?.Id is null ? null : positionId, limit + 1, token);
        string? next = null;
        if (rows.Count > limit)
        {
            rows.RemoveAt(limit);
            next = $"{positionId:N}.{rows[^1].Event.Kind}.{rows[^1].Event.Id:N}";
        }
        return new StockPositionTimeline("position-timeline", metadata.AsOf, true, metadata.HasUndatedEvents, positionId,
            position.Layer.PurchaseId, position.OriginPlacementId, position.Layer.DeliveryId, position.Location, next, rows.Select(r => r.Event).ToList(), position,
            await BuyerReservationHistory.Read(connection, tx, positionId, null, buyerAfter, limit, buyerHistory, token));
    }

    internal static Task<List<StockTimelineAtPosition>> ReadEvents(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid scope, bool lot, int? revision, string? kind, Guid? eventId, Guid? positionId, int limit, CancellationToken token) =>
        Rows(connection, tx, ScopedEvents(lot) + "\n" + """
            SELECT e.kind,e.id,e.command_id,e.correlation_id,e.occurred_at,e.quantity,e.physical_delta,e.reserved_delta,
                CASE WHEN e.kind IN ('transfer-in','transfer-out') THEN
                    COALESCE((SELECT sum(b.quantity) FROM brickvault.placement_transfer_backing b
                              WHERE b.transfer_id=e.id),0)::integer * sign(e.physical_delta)::integer
                    WHEN e.kind='stock-loss' THEN
                    -COALESCE((SELECT sum(r.quantity) FROM brickvault.stock_loss_offer_reductions r WHERE r.loss_id=e.id),0)::integer
                    ELSE e.initial_backing END,
                e.location_id,e.location_code,e.reason,e.related_position_id,e.related_location_id,e.related_location_code,
                e.observation_id,
                CASE WHEN e.kind='count' THEN (
                    SELECT s.id FROM brickvault.stock_shortage_cases s
                    JOIN brickvault.stock_count_observations opening ON opening.id=s.id
                    LEFT JOIN brickvault.commands closing ON closing.command_id=s.resolved_by_command_id
                    WHERE s.position_id=e.position_id AND opening.expected_purchase_revision<e.purchase_revision
                        AND (s.resolved_by_command_id IS NULL OR e.purchase_revision<closing.revision)
                    ORDER BY opening.expected_purchase_revision DESC LIMIT 1
                ) ELSE e.case_id END,
                e.posting_id,e.hold_id,e.hold_purpose,e.offer_id,e.ledger_at_witness,e.purchase_revision,e.position_id,
                CASE WHEN e.kind LIKE 'fulfillment-%' THEN (SELECT sum(CASE WHEN m.to_state='quarantine' THEN quantity WHEN m.from_state='quarantine' THEN -quantity ELSE 0 END)::integer FROM brickvault.fulfillment_movements m WHERE m.event_id=e.id AND coalesce(m.returned_position_id,m.position_id)=e.position_id) WHEN output.disposition='retained' THEN output.quantity WHEN recovery.id IS NOT NULL
                    THEN CASE WHEN e.position_id=recovery.result_position_id THEN recovery.quarantine_quantity ELSE 0 END END,
                CASE WHEN e.kind='part-out' THEN e.id ELSE output.part_out_id END,fulfillment.order_id::text
            FROM (
                SELECT * FROM events
                WHERE $2::integer IS NULL OR (purchase_revision,kind COLLATE "C",id,position_id)<($2,$3::text COLLATE "C",$4::uuid,$5::uuid)
                ORDER BY purchase_revision DESC,kind COLLATE "C" DESC,id DESC,position_id DESC LIMIT $6
            ) e LEFT JOIN brickvault.stock_loss_recoveries recovery ON e.kind='stock-loss-recovery' AND recovery.id=e.id
            LEFT JOIN brickvault.fulfillment_events fulfillment ON e.kind LIKE 'fulfillment-%' AND fulfillment.id=e.id
            LEFT JOIN brickvault.stock_part_out_outputs output ON e.kind='part-out-output' AND output.delivery_id=e.id
            ORDER BY e.purchase_revision DESC,e.kind COLLATE "C" DESC,e.id DESC,e.position_id DESC
            """, r => new StockTimelineAtPosition(r.GetGuid(23), new StockPositionTimelineEvent(r.GetString(0),r.GetGuid(1),r.GetGuid(2),r.GetGuid(3),r.GetInt32(22),Optional<DateTime>(r,4),
                r.GetInt32(5),r.GetInt32(6),r.GetInt32(7),r.GetInt32(8),r.GetGuid(9),Text(r,10),Text(r,11),
                Optional<Guid>(r,12),Optional<Guid>(r,13),Text(r,14),Optional<Guid>(r,15),Optional<Guid>(r,16),
                Optional<Guid>(r,17),Optional<Guid>(r,18),Text(r,19),Optional<Guid>(r,20),Optional<int>(r,21),Optional<int>(r,24),Optional<Guid>(r,25),Text(r,26))),
            token, scope, Nullable(NpgsqlDbType.Integer,revision), Nullable(NpgsqlDbType.Text,kind),
            Nullable(NpgsqlDbType.Uuid,eventId), Nullable(NpgsqlDbType.Uuid,positionId), limit);

    private static string? Text(NpgsqlDataReader reader, int ordinal) =>
        reader.IsDBNull(ordinal) ? null : reader.GetString(ordinal);

    private static async Task<(int Revision, string Kind, Guid Id)?> Cursor(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid positionId, string? after, CancellationToken token)
    {
        if (after is null) return null;
        if (after.Length > 85) throw InvalidCursor();
        var parts = after.Split('.');
        if (parts.Length != 3 || !Guid.TryParseExact(parts[0],"N",out var scope) || scope != positionId ||
            parts[1] is not ("putaway" or "transfer-in" or "transfer-out" or "count" or "hold" or "hold-release" or
            "stock-loss" or "offer-backing" or "quarantine" or "quarantine-release" or "offer-withdrawal" or "shortage-closure" or "stock-loss-recovery"
            or "figure-input" or "part-out" or "part-out-output" or "set-inspection" or "fulfillment-pick" or "fulfillment-recover" or "fulfillment-return" or "fulfillment-inspect" or "fulfillment-handoff") ||
            !Guid.TryParseExact(parts[2],"N",out var id)) throw InvalidCursor();
        await using var anchor = Query(connection, tx, ScopedEvents(false) + "\n" + """
            SELECT purchase_revision FROM events WHERE kind=$2 AND id=$3
            """,positionId,parts[1],id);
        if (await anchor.ExecuteScalarAsync(token) is not int revision) throw InvalidCursor();
        return (revision,parts[1],id);
    }

    private static Fault InvalidCursor() =>
        new(400,"invalid_timeline_cursor","Use the next cursor from this stock position's timeline.");
}
