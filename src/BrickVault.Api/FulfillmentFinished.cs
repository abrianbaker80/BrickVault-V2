using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentCustody
{
    private static async Task MoveFinished(NpgsqlConnection c, NpgsqlTransaction tx, OrderState order,
        FulfillmentCommand cmd, Guid eventId, CancellationToken token)
    {
        var lot = Id(cmd.InventoryId);
        var tote = Required(cmd.ToteCode);
        var restoring = cmd.Action == "finished-restore";
        if (cmd.PositionId is not Guid position || position == Guid.Empty || cmd.Quantity != 1 ||
            cmd.FinishedEventId is not Guid demand || cmd.FinishedBindingId is not Guid binding ||
            cmd.ParcelId.HasValue || cmd.ParcelLabel is not null || cmd.SourceState is not null ||
            cmd.BinCode is null || cmd.ItemNumber is null || cmd.Condition is not ("N" or "U")) throw Invalid();
        if (restoring)
        {
            if (cmd.PickId is null || cmd.Inspection != "sellable") throw Invalid();
            Required(cmd.Reason, 500);
            Required(cmd.Evidence, 500);
        }
        else
        {
            if (cmd.PickId.HasValue || cmd.Inspection is not null || cmd.Reason is not null || cmd.Evidence is not null)
                throw Invalid();
            if (!order.Trusted || !CustomerDemand.OpenStatus(order.Status))
                throw Blocked("Resolve the current order evidence before picking.");
        }

        await using (var gate = Query(c, tx, "SELECT brickvault.lock_finished_order_sources($1)", new long[] { lot }))
            await gate.ExecuteNonQueryAsync(token);
        var source = (await FinishedFulfillmentSource.Read(c, tx, order.Id, 2, token))
            .SingleOrDefault(s => s.InventoryId == cmd.InventoryId);
        if (source?.Catalog is not { } item || !source.Reserved || source.EventId != demand ||
            source.BindingId != binding || position != source.PositionId || source.PickId != cmd.PickId ||
            (restoring ? source.ToteCode != tote : source.Review)) throw Stale();
        if (cmd.BinCode != source.BinCode || cmd.ItemNumber != item.ItemNumber || cmd.ColorId != item.ColorId ||
            (cmd.Condition == "U" ? "used" : "new") != item.Condition || cmd.FinishedSetContents != source.SetContents)
            throw Blocked("Check the exact build, bin, item, color, condition and set contents before moving it.");

        // The event is both the order-version increment and the custody movement.
        // A single exact unit keeps its original material slots throughout.
        await using var add = Query(c, tx, """
            INSERT INTO brickvault.fulfillment_events(id,command_id,order_id,order_revision,revision,kind,
                inventory_id,tote_code,bin_code,observed_condition,finished_position_id,finished_demand_id,
                finished_pick_id,finished_contents,reason,evidence)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
            """, eventId, cmd.CommandId, order.Id, order.Revision, checked(order.Version+1), cmd.Action, lot,
            tote, cmd.BinCode, cmd.Condition, position, demand, Uuid(cmd.PickId), SetContents.Parameter(cmd.FinishedSetContents),
            Str(cmd.Reason), Str(cmd.Evidence));
        await add.ExecuteNonQueryAsync(token);
        if (restoring && order.Trusted)
            await CustomerDemand.ReleaseRestored(c, tx, order.Id, order.Revision, lot, demand, binding, token);
    }
}
