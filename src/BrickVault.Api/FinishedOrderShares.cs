using System.Data;
using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedOrderShare(Guid PurchaseId, string PurchaseReference, string MaterialMinor, string Share);
internal sealed record FinishedOrderShares(string OrderId, int OrderRevision, int CustodyVersion, string InventoryId,
    Guid PositionId, Guid EventId, Guid BindingId, Guid PackId, Guid ParcelId, string Currency, string Merchandise,
    string Unallocated, string Reason, IReadOnlyList<FinishedOrderShare> Purchases);

internal sealed partial class FulfillmentCustody
{
    internal async Task<FinishedOrderShares> SaleShares(string orderId, Guid packId, int version, CancellationToken token)
    {
        var id = Id(orderId);
        await using var c = await db.OpenConnectionAsync(token);
        await using var tx = await c.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(c, tx, token);

        // The pack identifies one physical unit, even if the accepted line requests
        // more. An old pack for the same parcel cannot identify a replacement.
        var source = (await FinishedFulfillmentSource.Read(c, tx, id, version, token))
            .SingleOrDefault(row => row.PackId == packId);
        if (source is not { Reserved: true, Review: false, InspectionRequired: false, ParcelId: Guid parcel })
            throw Stale();
        var order = await Order(c, tx, id, token);
        if (!order.Trusted || !CustomerDemand.OpenStatus(order.Status)) throw Stale();
        var revision = await OrderRevisions.Revision(c, tx, id, order.Revision, token) ?? throw Stale();
        var line = revision.Lines.SingleOrDefault(row => row.InventoryId == source.InventoryId);
        if (line is not { Quantity: > 0, CurrencyCode: "USD" } || revision.Cost.CurrencyCode != line.CurrencyCode ||
            FinancialMoney.Extended(FinancialMoney.Parse(line.UnitPrice), 1) is not { } amount) throw Stale();

        var evidence = (await Rows(c, tx, """
            SELECT u.project_id,s.unit_price
            FROM brickvault.finished_order_sources s
            JOIN brickvault.project_consumptions u ON u.command_id=s.position_id
            JOIN brickvault.finished_packed_units p ON p.position_id=s.position_id AND p.inventory_id=s.inventory_id
            WHERE s.usable AND s.binding_id=$1 AND s.position_id=$2 AND s.inventory_id=$3
              AND p.pack_id=$4 AND p.order_id=$5 AND p.parcel_id=$6
            """, r => (Project: r.GetGuid(0), Price: Text(r, 1)),
            token, source.BindingId, source.PositionId, Id(source.InventoryId), packId, id, parcel)).SingleOrDefault();
        if (FinancialMoney.Parse(evidence.Price) != amount) throw Stale();

        var sale = await BuildProjects.PostedSale(c, tx, evidence.Project, source.PositionId, amount, line.CurrencyCode, token);
        static string Exact(decimal value) => value.ToString("0.############################", CultureInfo.InvariantCulture);
        return new(Decimal(id), order.Revision, order.Version, source.InventoryId, source.PositionId, source.EventId,
            source.BindingId, packId, parcel, line.CurrencyCode, Exact(sale.Merchandise), Exact(sale.Unallocated), sale.Reason,
            sale.Purchases.Select(row => new FinishedOrderShare(row.PurchaseId, row.Reference,
                Exact(row.MaterialMinor), Exact(row.Share))).ToArray());
    }
}

internal sealed partial class BuildProjects
{
    internal static async Task<BuildRevenue.Sale> PostedSale(NpgsqlConnection c, NpgsqlTransaction tx, Guid projectId,
        Guid positionId, decimal amount, string currency, CancellationToken token)
    {
        var posted = await ReadUseEvidence(c, tx, projectId, positionId, token, includeSources: false);
        var opening = posted.OpeningMaterials is { Count: > 0 };
        return BuildRevenue.SplitMerchandise(amount, currency, posted.Materials,
            opening ? [] : await PostedContributions(c, tx, positionId, token), opening);
    }
}
