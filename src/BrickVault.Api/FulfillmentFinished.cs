using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentCustody
{
    private static async Task ReceiveFinished(NpgsqlConnection c, NpgsqlTransaction tx, OrderState order,
        FulfillmentCommand cmd, Guid eventId, CancellationToken token)
    {
        var lot = Id(cmd.InventoryId);
        if (cmd.Quantity != 1 || cmd.PositionId is not Guid position || position == Guid.Empty ||
            cmd.DestinationLocationId is not Guid bin || cmd.FinishedPackId is not Guid pack ||
            cmd.FinishedEventId is not Guid handoff || cmd.ParcelId is not Guid parcel ||
            cmd.Condition is not ("N" or "U" or "damaged" or "unverified") ||
            cmd.FinishedBindingId.HasValue || cmd.PickId.HasValue || cmd.ToteCode is not null ||
            cmd.SourceState is not null || cmd.Inspection is not null) throw Invalid();
        var reason = Required(cmd.Reason,240);
        var evidence = Required(cmd.Evidence,500);
        var label = Required(cmd.BinCode,48);
        // The parcel may have been repacked before handoff. Match the label
        // attached to the shipped pack, never an earlier postage purchase.
        await using var check = Query(c,tx,"""
            SELECT 1 FROM brickvault.finished_shipments s
            JOIN brickvault.fulfillment_parcels p ON p.id=s.parcel_id
            JOIN brickvault.fulfillment_handoff_shipping h ON h.handoff_id=s.handoff_id
            JOIN brickvault.fulfillment_shipping_documents d ON d.id=h.document_id
            JOIN brickvault.fulfillment_postage po ON po.id=d.postage_id
            JOIN brickvault.project_outputs o ON o.command_id=s.position_id
            WHERE s.order_id=$1 AND s.inventory_id=$2 AND s.position_id=$3 AND s.pack_id=$4
              AND s.handoff_id=$5 AND s.parcel_id=$6 AND p.label=$7 AND po.tracking_number=$8
              AND o.catalog->>'itemNumber'=$9 AND (o.catalog->>'colorId')::integer IS NOT DISTINCT FROM $10
              AND NOT EXISTS (SELECT FROM brickvault.finished_returns r WHERE r.pack_id=s.pack_id)
            """,order.Id,lot,position,pack,handoff,parcel,Required(cmd.ParcelLabel),Required(cmd.TrackingNumber,150),
            Required(cmd.ItemNumber,128),Nullable(NpgsqlTypes.NpgsqlDbType.Integer,cmd.ColorId));
        if (await check.ExecuteScalarAsync(token) is null) throw Stale();

        await using var save = Query(c,tx,"""
            INSERT INTO brickvault.fulfillment_events(id,command_id,order_id,order_revision,revision,kind,
                inventory_id,parcel_id,finished_position_id,finished_pack_id,observed_condition,finished_contents,
                destination_location_id,bin_code,reason,evidence)
            VALUES ($1,$2,$3,$4,$5,'finished-return',$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
            """,eventId,cmd.CommandId,order.Id,order.Revision,checked(order.Version+1),lot,parcel,position,
            pack,cmd.Condition,SetContents.Parameter(cmd.FinishedSetContents),bin,label,reason,evidence);
        await save.ExecuteNonQueryAsync(token);
        var target = (await Rows(c,tx,"""
            SELECT r.review_id,r.revision,r.inspection_version,e.bin_code
            FROM brickvault.finished_returns r JOIN brickvault.fulfillment_events e ON e.id=r.id
            WHERE r.id=$1
            """,r => (Review:r.GetGuid(0),Revision:r.GetInt32(1),Version:r.GetInt32(2),Code:r.GetString(3)),
            token,eventId)).Single();
        await FinishedInspections.RecordReturn(c,tx,new FinishedInspectionCommand(target.Review,position,
            target.Revision,target.Version,bin,target.Code,1,cmd.Condition=="damaged" ? "damaged" : "uncertain",
            "Received from a customer. Inspect the returned build before releasing quarantine.",false),token);
    }

    private static async Task MoveFinished(NpgsqlConnection c, NpgsqlTransaction tx, OrderState order,
        FulfillmentCommand cmd, Guid eventId, CancellationToken token)
    {
        var lot = Id(cmd.InventoryId);
        var tote = Required(cmd.ToteCode);
        var restoring = cmd.Action == "finished-restore";
        var hold = restoring && cmd.Inspection == "quarantine";
        var packing = cmd.Action == "finished-pack";
        var unpacking = cmd.Action == "finished-unpack";
        if (cmd.PositionId is not Guid position || position == Guid.Empty || cmd.Quantity != 1 ||
            cmd.FinishedEventId is not Guid demand || cmd.FinishedBindingId is not Guid binding ||
            cmd.SourceState is not null || cmd.BinCode is null || cmd.ItemNumber is null ||
            (cmd.Condition is not ("N" or "U") && !(hold && cmd.Condition == "damaged")) ||
            cmd.PickId.HasValue != (cmd.Action != "finished-pick") ||
            cmd.FinishedPackId.HasValue != unpacking || (!hold && cmd.Inspection != (restoring ? "sellable" : null))) throw Invalid();
        if (packing || unpacking)
        {
            if (!cmd.ParcelId.HasValue || cmd.ParcelId == Guid.Empty) throw Invalid();
            Required(cmd.ParcelLabel);
        }
        else if (cmd.ParcelId.HasValue || cmd.ParcelLabel is not null) throw Invalid();

        if (restoring || unpacking) Required(cmd.Reason, 500);
        else if (cmd.Reason is not null) throw Invalid();
        if (restoring) Required(cmd.Evidence, 500);
        else if (cmd.Evidence is not null) throw Invalid();
        var forward = !restoring && !unpacking;
        if (forward && (!order.Trusted || !CustomerDemand.OpenStatus(order.Status)))
            throw Blocked("Resolve the current order evidence before picking or packing.");

        await using (var gate = Query(c, tx, "SELECT brickvault.lock_finished_order_sources($1)", new long[] { lot }))
            await gate.ExecuteNonQueryAsync(token);
        var source = (await FinishedFulfillmentSource.Read(c, tx, order.Id, 3, token))
            .SingleOrDefault(s => s.InventoryId == cmd.InventoryId);
        if (source?.Catalog is not { } item || !source.Reserved || source.EventId != demand ||
            source.BindingId != binding || position != source.PositionId || source.PickId != cmd.PickId ||
            (cmd.PickId.HasValue && source.ToteCode != tote) || (forward && source.Review) ||
            source.PackId != cmd.FinishedPackId ||
            (unpacking && (source.ParcelId != cmd.ParcelId || source.ParcelLabel != cmd.ParcelLabel))) throw Stale();
        // An alternate restore confirms the destination label under the database
        // lock. The original bin is already witnessed by the exact loose pick.
        if ((!cmd.DestinationLocationId.HasValue && cmd.BinCode != source.BinCode) || cmd.ItemNumber != item.ItemNumber || cmd.ColorId != item.ColorId ||
            (cmd.Condition != "damaged" && (cmd.Condition == "U" ? "used" : "new") != item.Condition) ||
            (cmd.FinishedSetContents is null) != (source.SetContents is null) ||
            hold != (cmd.Condition == "damaged" || cmd.FinishedSetContents != source.SetContents))
            throw Blocked("Check the exact build, bin, item, color, condition and set contents before moving it.");
        if (packing) await ConfirmParcel(c, tx, order, cmd, tote, token);

        Guid? review = hold ? Guid.NewGuid() : null;
        // The event is both the order-version increment and the custody movement.
        // A single exact unit keeps its original material slots throughout.
        await using var add = Query(c, tx, """
            INSERT INTO brickvault.fulfillment_events(id,command_id,order_id,order_revision,revision,kind,
                inventory_id,tote_code,bin_code,observed_condition,finished_position_id,finished_demand_id,
                finished_pick_id,finished_contents,reason,evidence,parcel_id,finished_pack_id,destination_location_id,finished_review_id)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)
            """, eventId, cmd.CommandId, order.Id, order.Revision, checked(order.Version+1), cmd.Action, lot,
            tote, cmd.BinCode, cmd.Condition, position, demand, Uuid(cmd.PickId), SetContents.Parameter(cmd.FinishedSetContents),
            Str(cmd.Reason), Str(cmd.Evidence), Uuid(cmd.ParcelId), Uuid(cmd.FinishedPackId), Uuid(cmd.DestinationLocationId), Uuid(review));
        await add.ExecuteNonQueryAsync(token);
        if (review.HasValue)
        {
            // Read the witnessed bin after the stock revision is visible. A return
            // to the original bin advances inspection history alone.
            var target = (await Rows(c, tx, """
                SELECT o.revision,o.inspection_version,o.location_id,e.bin_code
                FROM brickvault.fulfillment_events e
                JOIN brickvault.current_project_outputs o ON o.command_id=e.finished_position_id
                WHERE e.id=$1
                """, r => (Revision:r.GetInt32(0), Version:r.GetInt32(1), Bin:r.GetGuid(2), Label:r.GetString(3)), token, eventId)).Single();
            var damaged = cmd.Condition == "damaged";
            var inspection = new FinishedInspectionCommand(review.Value, position, target.Revision, target.Version,
                target.Bin, target.Label, 1, damaged ? "damaged" : "match",
                damaged ? "Damage observed during order return." : "Different set contents observed during order return.",
                false, damaged ? null : cmd.FinishedSetContents);
            await FinishedInspections.RecordReturn(c, tx, inspection, token);
        }
        else if (restoring && order.Trusted)
            await CustomerDemand.ReleaseRestored(c, tx, order.Id, order.Revision, lot, demand, binding, token);
    }

    // The shipping lock serializes order, address and parcel edits. Check the
    // current buyer as well: reassignment need not change the pack version.
    internal static async Task<FinishedPostagePack[]?> VerifyPostage(NpgsqlConnection c, NpgsqlTransaction tx, long id,
        Guid parcel, IReadOnlyList<FinishedPostagePack>? supplied, CancellationToken token)
    {
        var lots = await Rows(c, tx, """
            SELECT inventory_id FROM brickvault.finished_packed_units WHERE order_id=$1 AND parcel_id=$2
            """, r => r.GetInt64(0), token, id, parcel);
        if (lots.Count == 0)
        {
            if (supplied is not null) throw Stale();
            return null;
        }
        if (supplied is null || supplied.Count != lots.Count || supplied.Any(p => p is null)) throw Stale();
        await using (var gate = Query(c, tx, "SELECT brickvault.lock_finished_order_sources($1)", lots.ToArray()))
            await gate.ExecuteNonQueryAsync(token);
        var order = await Order(c, tx, id, token);
        if (!order.Trusted || !CustomerDemand.OpenStatus(order.Status)) throw Stale();
        var sources = (await FinishedFulfillmentSource.Read(c, tx, id, 3, token))
            .Where(s => s.ParcelId == parcel).ToArray();
        if (sources.Length != lots.Count || sources.Any(s => s.Review || !s.Reserved || s.InspectionRequired || !s.PackId.HasValue))
            throw Stale();
        var packs = sources.Select(s => new FinishedPostagePack(s.PackId!.Value, s.PositionId, s.EventId, s.BindingId))
            .OrderBy(p => p.PackId).ToArray();
        if (!packs.SequenceEqual(supplied.OrderBy(p => p.PackId))) throw Stale();
        var balances = await Rows(c, tx, """
            SELECT DISTINCT inventory_id,state FROM brickvault.fulfillment_balances WHERE order_id=$1 AND parcel_id=$2
            """, r => (Lot: r.GetInt64(0), State: r.GetString(1)), token, id, parcel);
        if (balances.Any(b => b.State != "packed")) throw Stale();
        foreach (var balance in balances) await CanShip(c, tx, order, balance.Lot, token);
        return packs;
    }

    internal static async Task RequireReceiptShipping(NpgsqlConnection c, NpgsqlTransaction tx, long order,
        Guid parcel, CancellationToken token)
    {
        await using var check = Query(c, tx, """
            SELECT 1 FROM brickvault.finished_packed_units WHERE order_id=$1 AND parcel_id=$2
            """, order, parcel);
        if (await check.ExecuteScalarAsync(token) is not null)
            throw new Fault(409, "finished_handoff_pending",
                "This parcel contains a finished build. Keep the whole parcel in custody pending finished-item shipping.");
    }
}
