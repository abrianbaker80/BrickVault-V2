using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentCustody(NpgsqlDataSource db)
{
    private sealed record OrderState(long Id,int Revision,int Version,string Status,bool Trusted);
    private static long Id(string? value) => value is not null && OrderRevisions.ParseOrderId(value,out var id) ? id : throw Invalid();
    private static string Decimal(long id) => id.ToString(CultureInfo.InvariantCulture);
    private static string? Text(NpgsqlDataReader row,int i) => row.IsDBNull(i) ? null : row.GetString(i);
    private static NpgsqlParameter Str(string? value) => Nullable(NpgsqlDbType.Text,value);
    private static NpgsqlParameter Uuid(Guid? value) => Nullable(NpgsqlDbType.Uuid,value);
    private static Fault Invalid() => new(400,"invalid_fulfillment_command","Confirm the order, selected stock, quantities and required evidence.");
    private static Fault Blocked(string message) => new(409,"fulfillment_blocked",message);
    private static Fault Stale() => new(409,"fulfillment_stale","Reload this order and review its latest revision and custody.");
    private static string Required(string? value,int max=64) => !string.IsNullOrWhiteSpace(value) && value.Length<=max &&
        value==value.Trim() && !value.Any(char.IsControl) ? value : throw Invalid();
    private static async Task<OrderState> Order(NpgsqlConnection c,NpgsqlTransaction tx,long id,CancellationToken token)
    {
        var rev=(await Rows(c,tx,"""
            SELECT r.revision,r.status,coalesce((SELECT max(revision) FROM brickvault.fulfillment_events WHERE order_id=$1),0),
              EXISTS(SELECT FROM brickvault.sim_customer_demand_frontiers f WHERE f.order_id=r.order_id AND f.revision=r.revision)
            FROM brickvault.sim_order_revisions r WHERE r.order_id=$1 ORDER BY r.revision DESC LIMIT 1
            """,r=>(Rev:r.GetInt32(0),Status:r.GetString(1),Version:r.GetInt32(2),Reconciled:r.GetBoolean(3)),token,id)).SingleOrDefault();
        if(rev.Rev==0) throw new Fault(404,"unknown_fulfillment_order","No accepted order revision exists.");
        return new(id,rev.Rev,rev.Version,rev.Status,rev.Reconciled && await CustomerDemand.Trusted(c,tx,id,token));
    }

    internal async Task<FulfillmentCustodyPage> Get(string orderId,CancellationToken token, int finishedSupported = 0, bool includeLabels = false,
        bool includeReturnBins = false, bool includeReturnReview = false, bool finishedHandoff = false,
        bool includeFinishedManifest = false, bool includeFinishedReturns = false)
    {
        var id=Id(orderId);
        await using var c=await db.OpenConnectionAsync(token);
        await using var tx=await c.BeginTransactionAsync(IsolationLevel.RepeatableRead,token);
        await Migration.CheckWithin(c,tx,token);
        var order=await Order(c,tx,id,token);
        var sources=await Rows(c,tx,"""
            SELECT s.inventory_id,s.position_id,s.location_id,s.bin_code,s.item_number,s.color_id,s.condition,s.quantity,
              s.delivery_id,s.purchase_id,s.catalog_id,s.catalog_revision,s.item_name,least(s.quantity,
              coalesce((SELECT sum(e.short_delta) FROM brickvault.fulfillment_events e
                WHERE e.order_id=s.order_id AND e.inventory_id=s.inventory_id AND e.position_id=s.position_id),0))::integer,s.variant_details
            FROM brickvault.fulfillment_pick_plan s JOIN brickvault.financial_receipt_fifo receipt ON receipt.delivery_id=s.delivery_id
            WHERE s.order_id=$1
            ORDER BY s.bin_code COLLATE "C",s.inventory_id,receipt.acquired_at,s.delivery_id,s.position_id
            """,r=>new FulfillmentPickSource(Decimal(r.GetInt64(0)),r.GetGuid(1),r.GetGuid(2),r.GetString(3),r.GetString(4),
                r.GetInt32(5),r.GetString(6),r.GetInt32(7),r.GetGuid(8),r.GetGuid(9),r.GetGuid(10),r.GetInt32(11),r.GetString(12),r.GetInt32(13),r.GetString(14)),token,id);
        var balances=await Balances(c,tx,id,token);
        var parcels=await Rows(c,tx,"""
            SELECT p.id,p.label,p.tote_code,s.pack_version,s.packed_quantity,s.handoff_event_id FROM brickvault.fulfillment_parcels p
            JOIN brickvault.fulfillment_parcel_status s ON s.parcel_id=p.id WHERE p.order_id=$1 ORDER BY p.label,p.id
            """,r=>new FulfillmentParcel(r.GetGuid(0),r.GetString(1),r.GetString(2),r.GetInt32(3),r.GetInt32(4),Optional<Guid>(r,5)),token,id);
        if (includeLabels && parcels.Count > 0)
        {
            var labels = order.Trusted && CustomerDemand.OpenStatus(order.Status)
                ? await Rows(c, tx, """
                    SELECT parcel_id,document_id,carrier,service,tracking_number,purchase_reference
                    FROM (
                        SELECT * FROM brickvault.current_handoff_labels WHERE order_id=$1 AND revision=$2
                        UNION ALL SELECT * FROM brickvault.finished_handoff_labels WHERE $3 AND order_id=$1 AND revision=$2
                    ) labels
                    ORDER BY parcel_id,carrier,tracking_number,purchase_reference,document_id
                    """, r => (Parcel: r.GetGuid(0), Label: new HandoffLabel(r.GetGuid(1), r.GetString(2),
                        r.GetString(3), r.GetString(4), r.GetString(5))), token, id, order.Revision, finishedHandoff)
                : [];
            var byParcel = labels.ToLookup(row => row.Parcel, row => row.Label);
            parcels = parcels.Select(p => p with { HandoffLabels = byParcel[p.Id].ToArray() }).ToList();
        }
        if (finishedHandoff && includeFinishedManifest && parcels.Any(p => p.HandoffEventId.HasValue))
        {
            // Use the immutable pick and postage witnesses. Current buyer, draft
            // and catalog records can change after the parcel leaves custody.
            var shipped = await Rows(c, tx, """
                SELECT s.handoff_id,s.pack_id,s.position_id,s.inventory_id::text,
                       line.item_number,line.item_name,line.condition,line.variant_details,
                       po.tracking_number,e.order_revision,e.recorded_at,pick.finished_contents,
                       ret.id,ret.location_id,re.bin_code,re.observed_condition,ret.received_at,re.reason,re.evidence,
                       stock.review_required,obs.state,re.finished_contents,line.color_id
                FROM brickvault.finished_shipments s
                JOIN brickvault.fulfillment_packed_lines line USING(order_id,parcel_id,inventory_id,position_id)
                JOIN brickvault.fulfillment_events e ON e.id=s.handoff_id
                JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id
                JOIN brickvault.fulfillment_shipping_documents d ON d.id=h.document_id
                JOIN brickvault.fulfillment_postage po ON po.id=d.postage_id
                JOIN brickvault.fulfillment_events pick ON pick.id=s.pick_id
                LEFT JOIN brickvault.finished_returns ret ON ret.pack_id=s.pack_id
                LEFT JOIN brickvault.fulfillment_events re ON re.id=ret.id
                LEFT JOIN brickvault.current_project_outputs stock ON stock.command_id=ret.position_id
                LEFT JOIN brickvault.finished_return_observations obs ON obs.id=ret.id
                WHERE s.order_id=$1 ORDER BY s.inventory_id,s.pack_id
                """, r => new ShippedBuild(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),r.GetString(4),
                    r.GetString(5),r.GetString(6),r.GetString(7),r.GetString(8),r.GetInt32(9),r.GetDateTime(10))
                {
                    ColorId = includeFinishedReturns ? Optional<int>(r,22) : null,
                    SetContents = includeFinishedReturns ? SetContents.Read(r,11) : null,
                    Returned = !includeFinishedReturns || r.IsDBNull(12) ? null :
                        new FinishedShipmentReceipt(r.GetGuid(12),r.GetGuid(13),r.GetString(14),r.GetString(15),
                            r.GetDateTime(16),r.GetString(17),r.GetString(18),r.GetBoolean(19),r.GetString(20),SetContents.Read(r,21))
                },token,id);
            var byHandoff = shipped.ToLookup(row => row.HandoffId);
            parcels = parcels.Select(p => p.HandoffEventId is Guid handoff && byHandoff.Contains(handoff)
                ? p with { ShippedBuilds = byHandoff[handoff].ToArray() } : p).ToList();
        }
        var events=await Rows(c,tx,"""
            SELECT id,command_id,revision,order_revision,kind,inventory_id,coalesce(position_id,finished_position_id),parcel_id,tote_code,reason,evidence,recorded_at,observed_condition,
                   CASE WHEN kind='finished-restore' THEN bin_code END,CASE WHEN kind='finished-restore' THEN destination_location_id END,
                   finished_review_id,CASE WHEN finished_review_id IS NOT NULL THEN finished_contents END
            FROM brickvault.fulfillment_events WHERE order_id=$1 ORDER BY revision DESC
            """,r=>new FulfillmentHistory(r.GetGuid(0),Optional<Guid>(r,1),r.GetInt32(2),r.GetInt32(3),r.GetString(4),
                r.IsDBNull(5)?null:Decimal(r.GetInt64(5)),Optional<Guid>(r,6),Optional<Guid>(r,7),Text(r,8),Text(r,9),Text(r,10),r.GetDateTime(11),Text(r,12),
                includeReturnBins ? Text(r,13) : null, includeReturnBins ? Optional<Guid>(r,14) : null,
                includeReturnReview ? Optional<Guid>(r,15) : null, includeReturnReview ? SetContents.Read(r,16) : null),token,id);
        if (!includeFinishedReturns && events.Any(e => e.Action == "finished-return"))
            throw new Fault(426, "finished_returns_upgrade_required", "Update Workbench to review returned finished builds.");
        var costs=await Rows(c,tx,"""
            SELECT m.event_id,m.pick_id,p.id,p.delivery_id,p.purchase_id,m.parcel_id,e.kind,b.currency,m.quantity,m.item_cost_minor
            FROM brickvault.fulfillment_movements m JOIN brickvault.fulfillment_events e ON e.id=m.event_id
            JOIN brickvault.current_placement_stock p ON p.id=m.position_id JOIN brickvault.purchases b ON b.id=p.purchase_id
            WHERE m.order_id=$1 AND m.basis_slots IS NOT NULL ORDER BY e.revision,m.id
            """,r=>new FulfillmentCost(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetGuid(3),r.GetGuid(4),r.GetGuid(5),
                r.GetString(6),r.GetString(7),r.GetInt32(8),Optional<decimal>(r,9)),token,id);
        var reviews=await Rows(c,tx,"""
            SELECT inventory_id,revision,cause,request_id,observation_id,state,finished_at,remote_scope,observed_quantity,backed_quantity
            FROM brickvault.fulfillment_restock_status WHERE order_id=$1 ORDER BY revision DESC,inventory_id,request_id
            """,r=>new FulfillmentRestockReview(Decimal(r.GetInt64(0)),r.GetInt32(1),r.GetString(2),r.GetGuid(3),r.GetGuid(4),
                r.GetString(5),Optional<DateTime>(r,6),Text(r,7),Optional<int>(r,8),r.GetInt32(9)),token,id);
        var amendments=await Rows(c,tx,"SELECT inventory_id,excess_quantity FROM brickvault.fulfillment_amendment_excess WHERE order_id=$1 ORDER BY inventory_id",
            r=>new FulfillmentAmendment(Decimal(r.GetInt64(0)),r.GetInt32(1)),token,id);
        var finished = await FinishedFulfillmentSource.Read(c, tx, id, finishedSupported, token);
        var opening = await OpeningPicks.ForOrder(c, tx, id, token);
        var protectedStock = opening is null && await OpeningReservations.Protected(c, tx, id, token);
        var missingClaim = opening is null && !protectedStock && await OpeningPicks.ReferencesAdmittedLot(c, tx, id, token);
        return new(orderId,order.Revision,order.Version,order.Status,order.Trusted,missingClaim,sources,balances,parcels,events,costs,reviews,amendments,opening)
        {
            ProtectedOpening = protectedStock,
            FinishedReturnBins = includeReturnBins,
            FinishedReturnReview = includeReturnReview,
            FinishedHandoff = finishedHandoff ? true : null,
            FinishedReturns = includeFinishedReturns ? true : null,
            Finished = finished.Count == 0 ? null : finished
        };
    }

    // The original accepted order line preserves the identity confirmed at pick even if catalog terms change later.
    private static Task<List<FulfillmentBalance>> Balances(NpgsqlConnection c,NpgsqlTransaction tx,long order,CancellationToken token) =>
        Rows(c,tx,"""
            SELECT b.pick_id,b.inventory_id,b.position_id,p.delivery_id,p.purchase_id,l.code,
              line->>'itemNumber',(line->>'colorId')::integer,line->>'condition',e.item_name,b.tote_code,b.parcel_id,parcel.label,b.state,b.quantity,brickvault.fulfillment_variant_details(line,o.set_contents)
            FROM brickvault.fulfillment_balances b JOIN brickvault.current_placement_stock p ON p.id=b.position_id
            JOIN brickvault.locations l ON l.id=p.location_id
            JOIN brickvault.offers o ON o.id=b.offer_id JOIN brickvault.fulfillment_events e ON e.id=b.pick_id
            JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
            JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=b.inventory_id::text
            LEFT JOIN brickvault.fulfillment_parcels parcel ON parcel.id=b.parcel_id
            WHERE b.order_id=$1 ORDER BY b.tote_code,parcel.label,b.inventory_id,p.id,b.pick_id,b.state
            """,r=>new FulfillmentBalance(r.GetGuid(0),Decimal(r.GetInt64(1)),r.GetGuid(2),r.GetGuid(3),r.GetGuid(4),r.GetString(5),
                r.GetString(6),r.GetInt32(7),r.GetString(8),r.GetString(9),r.GetString(10),Optional<Guid>(r,11),Text(r,12),r.GetString(13),r.GetInt32(14),r.GetString(15)),token,order);

    internal async Task<Receipt> Save(string orderId,FulfillmentCommand cmd,Guid correlationId,CancellationToken token,bool finishedHandoff=false)
    {
        var id=Id(orderId);
        if(cmd.CommandId==Guid.Empty || cmd.ExpectedOrderRevision<1 || cmd.ExpectedVersion<0 ||
            cmd.Action is not ("pick" or "short" or "pack" or "handoff" or "recover" or "return" or "inspect" or "substitution" or "finished-pick" or "finished-restore" or "finished-pack" or "finished-unpack" or "finished-return")) throw Invalid();
        if (cmd.TrackingNumber is not null && cmd.Action != "finished-return") throw Invalid();
        if (cmd.Action is not ("finished-pick" or "finished-restore" or "finished-pack" or "finished-unpack" or "finished-return") &&
            (cmd.FinishedPackId.HasValue || cmd.FinishedBindingId.HasValue || cmd.FinishedEventId.HasValue || cmd.FinishedSetContents is not null)) throw Invalid();
        if (cmd.Action != "handoff" && (cmd.PostageDocumentId.HasValue || cmd.ExpectedPackVersion.HasValue)) throw Invalid();
        if(cmd.DestinationLocationId.HasValue && (cmd.DestinationLocationId==Guid.Empty || cmd.Action is not ("return" or "recover" or "finished-restore" or "finished-return"))) throw Invalid();
        if(cmd.BinCode is not null) Required(cmd.BinCode,48);
        if(cmd.ToteCode is not null) Required(cmd.ToteCode);
        if(cmd.ParcelLabel is not null) Required(cmd.ParcelLabel);
        if(cmd.ItemNumber is not null) Required(cmd.ItemNumber,128);
        if(cmd.Reason is not null) Required(cmd.Reason,500);
        if(cmd.Evidence is not null) Required(cmd.Evidence,500);
        if(cmd.Action!="handoff" && cmd.Action!="substitution" && cmd.Quantity is not (>=1 and <=1000000)) throw Invalid();
        if (cmd.BasisMode is not null && (cmd.Action != "pick" || cmd.BasisMode != "fifo")) throw Invalid();
        var digest=LotOwnershipRules.Digest("fulfillment-custody",new {orderId,cmd});
        await using var c=await db.OpenConnectionAsync(token);
        await using var tx=await c.BeginTransactionAsync(IsolationLevel.ReadCommitted,token);
        await Migration.CheckWithin(c,tx,token);
        if(await CommandJournal.Replay(c,tx,cmd.CommandId,digest,token) is {} replay) return replay;
        var forward = cmd.Action is "finished-pick" or "finished-pack" or "pick" or "short" or "substitution" or "pack" or "handoff";
        if (forward) await OpeningPicks.LockAdmission(c, tx, token);
        await using(var guard=Query(c,tx,"SELECT pg_advisory_xact_lock(471139,65)")) await guard.ExecuteNonQueryAsync(token);
        var order=await Order(c,tx,id,token);
        if(order.Revision!=cmd.ExpectedOrderRevision || order.Version!=cmd.ExpectedVersion) throw Stale();
        await CustomerDemand.Lock(c,tx,id,order.Revision,token);
        await using(var guard=Query(c,tx,"""
            SELECT p.id FROM brickvault.purchases p WHERE EXISTS(
              SELECT FROM brickvault.fulfillment_movements m JOIN brickvault.placement_positions pos ON pos.id=m.position_id
              WHERE m.order_id=$1 AND pos.purchase_id=p.id) ORDER BY p.id FOR UPDATE
            """,id)) await guard.ExecuteNonQueryAsync(token);
        if (forward)
        {
            var scope = await OpeningPicks.Scope(c, tx, id, token);
            if (scope.Blocked || scope.OpeningReady.HasValue)
                throw Blocked("Review the order's opening reservations before moving receipt stock or recording handoff.");
            await using var pickup=Query(c,tx,"SELECT pickup OR nullif(trim(shipping_method),'') IS NULL FROM brickvault.fulfillment_order_queue WHERE order_id=$1 AND revision=$2",id,order.Revision);
            if(await pickup.ExecuteScalarAsync(token) is not false) throw Blocked("Review this order's shipping method before proceeding. Pickup orders require separate handling.");
        }
        var eid=Guid.NewGuid();
        try
        {
            switch(cmd.Action)
            {
                case "finished-return":
                    await ReceiveFinished(c,tx,order,cmd,eid,token); break;
                case "finished-pick": case "finished-restore": case "finished-pack": case "finished-unpack":
                    await MoveFinished(c,tx,order,cmd,eid,token); break;
                case "pick": case "short": case "substitution":
                    await Pick(c,tx,order,cmd,eid,token); break;
                case "handoff":
                    await Handoff(c,tx,order,cmd,eid,finishedHandoff,token); break;
                default:
                    await MoveCustody(c,tx,order,cmd,eid,token); break;
            }
            var result=new Receipt(cmd.CommandId,eid,checked(order.Version+1),"fulfillment-custody",correlationId);
            await CommandJournal.Append(c,tx,result,digest,null,token);
            await tx.CommitAsync(token);
            return result;
        }
        catch(PostgresException e) when(e.ConstraintName is "finished_custody_stale" or "finished_return_review_required") {throw Stale();}
        catch(PostgresException e) when(e.ConstraintName=="finished_tote_occupied")
        {throw Blocked("Check the unit and use this order’s exact tote or an empty tote for a new order.");}
        catch(PostgresException e) when(e.ConstraintName=="finished_custody_catalog")
        {throw Blocked("Review the catalog revision for this exact finished item before moving it.");}
        catch(PostgresException e) when(e.ConstraintName=="location_capacity_exceeded") {throw LocationCapacities.Rejection(e);}
        catch(PostgresException e) when(e.ConstraintName is "fulfillment_bin" or "location_destination_archived" or "finished_return_destination")
        {throw Blocked("Scan the selected active return bin. Choose another verified bin if this one was archived.");}
        catch(PostgresException e) when(e.ConstraintName=="opening_parcel_conflict")
        {throw Blocked("This label is assigned to an opening parcel. Choose another label.");}
        catch(PostgresException e) when(e.ConstraintName=="fulfillment_movement_source")
        {throw Blocked("This source's remaining custody changed. Review the current stock and order before continuing.");}
        catch(PostgresException e) when(e.ConstraintName is "current_postage_required" or "finished_handoff_incomplete" or "finished_handoff_pending")
        {throw Blocked("Reload custody and confirm the current tracking label for this exact parcel before handoff.");}
        catch(PostgresException e) when(e.SqlState==PostgresErrorCodes.UniqueViolation)
        {throw Blocked("This parcel, label or custody action was already recorded. Reload the order.");}
    }

    private static async Task Event(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,FulfillmentCommand cmd,Guid eid,CancellationToken token,int shortDelta=0,bool finishedManifest=false)
    {
        await using var add=Query(c,tx,"""
            INSERT INTO brickvault.fulfillment_events(id,command_id,order_id,order_revision,revision,kind,parcel_id,tote_code,
              inventory_id,position_id,reason,evidence,short_delta,bin_code,destination_location_id,observed_condition,basis_mode,
              handoff_document_id,handoff_pack_version,finished_manifest)
              VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)
            """,eid,cmd.CommandId,order.Id,order.Revision,checked(order.Version+1),cmd.Action,Uuid(cmd.ParcelId),Str(cmd.ToteCode),
            Nullable(NpgsqlDbType.Bigint,cmd.InventoryId is null?null:Id(cmd.InventoryId)),Uuid(cmd.PositionId),Str(cmd.Reason),Str(cmd.Evidence),shortDelta,Str(cmd.BinCode),Uuid(cmd.DestinationLocationId),Str(cmd.Action is "recover" or "return" or "inspect" ? cmd.Condition : null),Str(cmd.BasisMode),
            Uuid(cmd.PostageDocumentId), Nullable(NpgsqlDbType.Integer,cmd.ExpectedPackVersion),finishedManifest);
        await add.ExecuteNonQueryAsync(token);
    }
    private static async Task Move(NpgsqlConnection c,NpgsqlTransaction tx,long order,Guid eid,Guid pickId,long lot,Guid pos,
        Guid offer,string tote,Guid? parcel,string from,string to,int qty,int converted,CancellationToken token)
    {
        await using var add=Query(c,tx,"""
            INSERT INTO brickvault.fulfillment_movements(id,event_id,order_id,pick_id,inventory_id,position_id,offer_id,tote_code,parcel_id,
              from_state,to_state,quantity,from_offer) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
            """,Guid.NewGuid(),eid,order,pickId,lot,pos,offer,tote,Uuid(parcel),from,to,qty,converted);
        await add.ExecuteNonQueryAsync(token);
    }
}
