using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class CustomerDemand
{
    internal static async Task PickAllocation(NpgsqlConnection c,NpgsqlTransaction tx,long order,long lot,
        Guid position,int take,int converted,CancellationToken token)
    {
        var demand=(await Demands(c,tx,order,token)).Single(d=>d.InventoryId==lot);
        var allocations=(await Allocations(c,tx,demand.Id,token)).ToDictionary(a=>a.PositionId);
        if(demand.State!="active" || !allocations.TryGetValue(position,out var before) || before.Quantity<take ||
            converted!=Math.Min(before.FromOffer,take)) throw Stale();
        if(before.Quantity==take) allocations.Remove(position);
        else allocations[position]=before with {Quantity=before.Quantity-take,FromOffer=before.FromOffer-converted};
        await Append(c,tx,order,demand.Revision,lot,demand.BindingId,demand.State,demand.Reason,demand.Quantity,
            demand.ProtectedQuantity,allocations.Values,token);
    }

    private static async Task<(int Active,int Shipped)> FulfillmentCoverage(NpgsqlConnection c,NpgsqlTransaction tx,long order,
        long lot,CancellationToken token) =>
        (await Rows(c,tx,"""
            SELECT picked_quantity+packed_quantity,shipped_quantity FROM brickvault.fulfillment_line_progress
            WHERE order_id=$1 AND inventory_id=$2
            """,r=>(r.GetInt32(0),r.GetInt32(1)),token,order,lot)).SingleOrDefault();
}
