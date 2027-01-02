using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentCustody
{
    // Both parcel origins use the restore publisher's generation, independently of API quota policy.
    internal static async Task StampGeneration(NpgsqlConnection c, NpgsqlTransaction tx, CancellationToken token)
    {
        var generation = Environment.GetEnvironmentVariable("BV_PUBLICATION_GENERATION");
        if (generation is not null && !Guid.TryParseExact(generation,"D",out _)) throw new StartupFault("invalid_publication_generation");
        await using var stamp = Query(c,tx,"SELECT set_config('brickvault.publication_generation',$1,true)",generation ?? "");
        await stamp.ExecuteNonQueryAsync(token);
    }

    private static async Task Pick(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,FulfillmentCommand cmd,Guid eid,CancellationToken token)
    {
        if(!order.Trusted || !CustomerDemand.OpenStatus(order.Status)) throw Blocked("Resolve the current order evidence before picking.");
        var lot=Id(cmd.InventoryId);
        if(cmd.PositionId is not Guid position || position==Guid.Empty || cmd.ParcelId.HasValue || cmd.PickId.HasValue) throw Invalid();
        var line=(await Rows(c,tx,"""
            SELECT p.bin_code,p.item_number,p.color_id,p.condition,p.quantity,r.offer_id,r.from_offer_quantity,
                coalesce((SELECT sum(short_delta) FROM brickvault.fulfillment_events e WHERE e.order_id=p.order_id
                AND e.position_id=p.position_id AND e.inventory_id=p.inventory_id),0)::integer
            FROM brickvault.fulfillment_pick_plan p JOIN brickvault.current_buyer_reservations r USING(order_id,inventory_id,position_id)
            WHERE p.order_id=$1 AND p.inventory_id=$2 AND p.position_id=$3
            """,r=>(Bin:r.GetString(0),Item:r.GetString(1),Color:r.GetInt32(2),Condition:r.GetString(3),Quantity:r.GetInt32(4),
                Offer:r.GetGuid(5),FromOffer:r.GetInt32(6),Short:r.GetInt32(7)),token,order.Id,lot,position)).SingleOrDefault();
        if(line.Offer==Guid.Empty) throw Blocked("This order has no current pickable reservation at the selected position.");
        await VerifyLot(c,tx,order,lot,token);
        if(cmd.Action=="substitution")
        {
            Required(cmd.Reason,500);
            Required(cmd.Evidence,500);
            await Event(c,tx,order,cmd,eid,token);
            return;
        }
        var tote=Required(cmd.ToteCode);
        if(line.Bin!=cmd.BinCode || line.Item!=cmd.ItemNumber || line.Color!=cmd.ColorId || line.Condition!=cmd.Condition)
            throw Blocked("Confirm the allocated lot, bin, item number, color and condition at the physical position.");
        var qty=cmd.Quantity!.Value;
        if(qty>line.Quantity) throw Blocked("The confirmed quantity exceeds the remaining reservation at this position.");
        await using(var occupied=Query(c,tx,"""
            SELECT brickvault.pick_tote_conflict($2,$1,false)
            """,tote,order.Id))
            if(await occupied.ExecuteScalarAsync(token) is true) throw Blocked("Use this order’s active tote, or choose an empty tote for a new order.");
        if(cmd.Action=="short")
        {
            Required(cmd.Reason,500);
            if(qty+line.Short>line.Quantity) throw Blocked("This quantity is already reported short.");
            await Event(c,tx,order,cmd,eid,token,qty);
            return;
        }
        if (cmd.BasisMode == "fifo") await ConfirmMixedPick(c,tx,order,cmd,lot,position,line.Offer,token);
        await Event(c,tx,order,cmd,eid,token,-Math.Min(line.Short,qty));
        var converted=Math.Min(qty,line.FromOffer);
        await Move(c,tx,order.Id,eid,eid,lot,position,line.Offer,tote,null,"bin","picked",qty,converted,token);
        await CustomerDemand.PickAllocation(c,tx,order.Id,lot,position,qty,converted,token);
    }

    private static async Task ConfirmMixedPick(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,
        FulfillmentCommand cmd,long lot,Guid position,Guid offer,CancellationToken token)
    {
        Required(cmd.Evidence,500);
        // The operator witnesses indistinguishability. The ledger chooses the oldest eligible
        // receipt at this exact bin, with a persisted journal tie-breaker across purchases.
        await using var oldest = Query(c,tx,"""
            SELECT p.position_id
            FROM brickvault.fulfillment_pick_plan p
            JOIN brickvault.current_placement_stock source ON source.id=p.position_id
            JOIN brickvault.financial_receipt_fifo receipt ON receipt.delivery_id=source.delivery_id
            JOIN brickvault.current_placement_stock selected ON selected.id=$3 AND selected.location_id=source.location_id
            WHERE p.order_id=$1 AND p.inventory_id=$2 AND p.quantity>0
              AND (EXISTS(SELECT FROM brickvault.offer_backing left_behind
                JOIN brickvault.current_placement_stock peer ON peer.id=left_behind.placement_id
                WHERE left_behind.offer_id=$4 AND peer.location_id=selected.location_id AND peer.quantity>0
                    AND peer.delivery_id<>selected.delivery_id)
                OR EXISTS(SELECT FROM brickvault.fulfillment_movements prior
                    JOIN brickvault.fulfillment_events pick ON pick.id=prior.event_id
                    JOIN brickvault.current_placement_stock peer ON peer.id=prior.position_id
                    WHERE prior.order_id=$1 AND prior.inventory_id=$2 AND prior.offer_id=$4
                        AND prior.to_state='picked' AND pick.basis_mode='fifo'
                        AND peer.location_id=selected.location_id AND peer.delivery_id<>selected.delivery_id))
            ORDER BY receipt.acquired_at,source.delivery_id,p.position_id LIMIT 1
            """,order.Id,lot,position,offer);
        if (await oldest.ExecuteScalarAsync(token) is not Guid first || first != position)
            throw Blocked("For indistinguishable stock, confirm mixed-bin evidence and pick the oldest eligible receipt in this bin first.");
    }

    private static async Task ConfirmParcel(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,
        FulfillmentCommand cmd,string tote,CancellationToken token)
    {
        if(cmd.ParcelId is not Guid parcel || parcel==Guid.Empty) throw Invalid();
        var label=Required(cmd.ParcelLabel);
        await using(var create=Query(c,tx,"""
            INSERT INTO brickvault.fulfillment_parcels(id,order_id,tote_code,label) VALUES($1,$2,$3,$4) ON CONFLICT(id) DO NOTHING
            """,parcel,order.Id,tote,label)) await create.ExecuteNonQueryAsync(token);
        await using var match=Query(c,tx,"""
            SELECT EXISTS(SELECT FROM brickvault.fulfillment_parcels p JOIN brickvault.fulfillment_parcel_status s ON s.parcel_id=p.id
                WHERE p.id=$1 AND p.order_id=$2 AND p.tote_code=$3 AND p.label=$4 AND s.handoff_event_id IS NULL)
            """,parcel,order.Id,tote,label);
        if(await match.ExecuteScalarAsync(token) is not true) throw Blocked("The parcel label, order or tote differs, or the parcel already left custody.");
    }

    private static async Task MoveCustody(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,FulfillmentCommand cmd,Guid eid,CancellationToken token)
    {
        var qty=cmd.Quantity!.Value;
        var lot=Id(cmd.InventoryId);
        if(cmd.PickId is not Guid pick || cmd.PositionId is not Guid pos) throw Invalid();
        var state=cmd.Action=="pack"?"picked":Required(cmd.SourceState);
        var parcelFrom=cmd.Action=="pack"?null:cmd.ParcelId;
        var unit=(await Balances(c,tx,order.Id,token)).SingleOrDefault(b=>b.PickId==pick && b.InventoryId==cmd.InventoryId &&
            b.PositionId==pos && b.State==state && b.ParcelId==parcelFrom);
        var quarantineIntake=cmd.Action is "return" or "recover" && cmd.Inspection=="quarantine";
        if(unit is null || unit.Quantity<qty || unit.ToteCode!=cmd.ToteCode || unit.ItemNumber!=cmd.ItemNumber ||
            unit.ColorId!=cmd.ColorId || (quarantineIntake ? cmd.Condition is not ("N" or "U" or "damaged" or "unverified") : unit.Condition!=cmd.Condition))
            throw Blocked("Confirm the matching order, tote, lot, item, color, condition and remaining quantity.");
        var to=cmd.Action switch
        {
            "pack"=>"packed",
            "return" when state=="shipped" && cmd.Inspection=="quarantine"=>"quarantine",
            "inspect" when state=="quarantine" && cmd.Inspection=="sellable"=>"bin",
            "recover" when state is "picked" or "packed" or "recovery" && cmd.Inspection is "sellable" or "quarantine"
                => cmd.Inspection=="sellable"?"bin":"quarantine",
            _=>throw Invalid()
        };
        if(cmd.Action=="pack")
        {
            await CanShip(c,tx,order,lot,token);
            await ConfirmParcel(c,tx,order,cmd,unit.ToteCode,token);
        }
        else
        {
            Required(cmd.Reason,500);
            Required(cmd.Evidence,500);
            if(string.IsNullOrWhiteSpace(cmd.BinCode) || (!cmd.DestinationLocationId.HasValue && cmd.BinCode!=unit.BinCode) || unit.ParcelLabel!=cmd.ParcelLabel)
                throw Blocked("Scan the selected return bin and confirm the recorded parcel label before returning these units.");
            if(cmd.Action=="recover" && state!="recovery")
            {
                var excess=await Excess(c,tx,order.Id,lot,token);
                if(!order.Trusted || qty>excess) throw Blocked("Only a confirmed amendment's excess pieces can leave an active tote or parcel.");
            }
        }
        await Event(c,tx,order,cmd,eid,token);
        var offer=(await Rows(c,tx,"SELECT offer_id FROM brickvault.fulfillment_movements WHERE event_id=$1 AND from_state='bin'",
            r=>r.GetGuid(0),token,pick)).Single();
        await Move(c,tx,order.Id,eid,pick,lot,pos,offer,unit.ToteCode,cmd.ParcelId,state,to,qty,0,token);
    }

    private static async Task<int> Excess(NpgsqlConnection c,NpgsqlTransaction tx,long order,long lot,CancellationToken token)
    {
        await using var q=Query(c,tx,"""
            SELECT excess_quantity FROM brickvault.fulfillment_amendment_excess WHERE order_id=$1 AND inventory_id=$2
            """,order,lot);
        return await q.ExecuteScalarAsync(token) as int? ?? 0;
    }
    private static async Task VerifyLot(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,long lot,CancellationToken token)
    {
        var canonical=await OrderRevisions.Revision(c,tx,order.Id,order.Revision,token);
        var line=canonical?.Lines.SingleOrDefault(l=>l.InventoryId==Decimal(lot));
        if(canonical is null || line is null) throw Stale();
        var identity=(await LotOwnership.OrderLines(c,tx,order.Id,canonical,[line],token,useSavedResolution:false)).Single();
        await using var binding=Query(c,tx,"SELECT binding_id FROM brickvault.current_customer_demands WHERE order_id=$1 AND inventory_id=$2 AND state='active'",order.Id,lot);
        if(await binding.ExecuteScalarAsync(token) is not Guid expected || identity.Binding?.Id!=expected ||
            identity.Reason is not (null or "insufficient_backing" or "unverified_backing"))
            throw Blocked("Review the ordered variant and its verified lot binding before moving stock.");
    }

    private static async Task CanShip(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,long lot,CancellationToken token)
    {
        if(!order.Trusted || !CustomerDemand.OpenStatus(order.Status)) throw Blocked("Review the current accepted order before moving this stock.");
        await VerifyLot(c,tx,order,lot,token);
        await using var verified=Query(c,tx,"""
            SELECT EXISTS(SELECT FROM brickvault.current_customer_demands d JOIN brickvault.fulfillment_line_progress f
                USING(order_id,inventory_id) WHERE d.order_id=$1 AND d.inventory_id=$2 AND d.revision=$3 AND d.state='active'
                AND f.covered_quantity<=d.required_quantity)
            """,order.Id,lot,order.Revision);
        if(await verified.ExecuteScalarAsync(token) is not true)
            throw Blocked("Review the amended line and physically recover any excess stock before packing or handoff.");
    }
    private static async Task Handoff(NpgsqlConnection c,NpgsqlTransaction tx,OrderState order,FulfillmentCommand cmd,Guid eid,bool finishedHandoff,CancellationToken token)
    {
        if(cmd.ParcelId is not Guid parcel || parcel==Guid.Empty || cmd.Quantity.HasValue || cmd.PositionId.HasValue || cmd.InventoryId is not null) throw Invalid();
        Required(cmd.Reason,500); Required(cmd.Evidence,500); Required(cmd.ToteCode); Required(cmd.ParcelLabel);
        if (!finishedHandoff) await RequireReceiptShipping(c,tx,order.Id,parcel,token);
        if (cmd.PostageDocumentId is not Guid document || document == Guid.Empty || cmd.ExpectedPackVersion is not int packVersion || packVersion < 1)
            throw Blocked("Confirm the tracking label and current pack version for this parcel before handoff.");
        // The selected document pins the entire finished manifest including buyer
        // events, even if the pack version stayed the same after reassignment.
        var hasFinished = false;
        if (finishedHandoff)
        {
            var witness = await Rows(c,tx,"""
                SELECT d.finished_packs FROM brickvault.fulfillment_parcels p
                JOIN brickvault.fulfillment_shipping_documents d ON d.parcel_id=p.id
                WHERE p.order_id=$1 AND p.id=$2 AND p.label=$3 AND p.tote_code=$4
                  AND d.id=$5 AND d.kind='postage' AND d.pack_version=$6
                """, r => Text(r,0),token,order.Id,parcel,cmd.ParcelLabel!,cmd.ToteCode!,document,packVersion);
            if (witness.Count != 1) throw Blocked("Confirm the selected tracking label, parcel and tote.");
            var packs = witness[0] is string proof
                ? System.Text.Json.JsonSerializer.Deserialize<FinishedPostagePack[]>(proof,Wire.Json) : null;
            hasFinished = await VerifyPostage(c,tx,order.Id,parcel,packs,token) is not null;
        }
        var lines=(await Rows(c,tx,"""
            SELECT b.pick_id,b.inventory_id,b.position_id,b.offer_id,b.quantity FROM brickvault.fulfillment_balances b
            JOIN brickvault.fulfillment_parcels p ON p.id=b.parcel_id JOIN brickvault.fulfillment_parcel_status s ON s.parcel_id=p.id
            WHERE b.order_id=$1 AND b.parcel_id=$2 AND b.tote_code=$3 AND p.label=$4 AND b.state='packed'
                AND s.handoff_event_id IS NULL AND NOT EXISTS(SELECT FROM brickvault.fulfillment_balances other
                    WHERE other.parcel_id=p.id AND other.state='recovery')
            ORDER BY b.inventory_id,b.position_id,b.pick_id
            """,r=>(Pick:r.GetGuid(0),Lot:r.GetInt64(1),Position:r.GetGuid(2),Offer:r.GetGuid(3),Qty:r.GetInt32(4)),
            token,order.Id,parcel,cmd.ToteCode!,cmd.ParcelLabel!));
        if(lines.Count==0 && !hasFinished) throw Blocked("Confirm the current parcel, tote and packed stock. A dispatched or recovery parcel cannot be handed off.");
        foreach(var lot in lines.Select(l=>l.Lot).Distinct()) await CanShip(c,tx,order,lot,token);
        await StampGeneration(c,tx,token);
        await Event(c,tx,order,cmd,eid,token,finishedManifest:hasFinished);
        foreach(var line in lines)
            await Move(c,tx,order.Id,eid,line.Pick,line.Lot,line.Position,line.Offer,cmd.ToteCode!,parcel,"packed","shipped",line.Qty,0,token);
    }
}
