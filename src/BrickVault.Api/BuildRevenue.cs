using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectPurchaseShare(Guid PurchaseId, string PurchaseReference, string MaterialMinor, int ShareMinor);
internal sealed record ProjectResaleAllocation(string Currency, int SaleMinor, int UnallocatedMinor, string Reason,
    IReadOnlyList<ProjectPurchaseShare> Purchases);

internal sealed record MaterialContribution(Guid DeliveryId, Guid PurchaseId, string Reference, string Currency,
    decimal ItemMinor, decimal AdjustmentMinor, bool SourceVerified);

// Held and consumed receipts supply the same cost evidence. Quantity and
// custody checks remain specific to the planning and completed-build paths.
internal interface IMaterialCost
{
    Guid DeliveryId { get; }
    string Currency { get; }
    string? ItemCostMinor { get; }
    string AdjustmentMinor { get; }
    bool AdjustmentsComplete { get; }
    bool UntrackedMaterials { get; }
}

// One weight per source purchase, independent of bins, quantity and the order in
// which materials were received. Use the same cumulative boundaries as M6.
internal static class BuildRevenue
{
    internal sealed record PurchaseAmount(Guid PurchaseId, string Reference, decimal MaterialMinor, decimal Share);
    internal sealed record Sale(decimal Merchandise, decimal Unallocated, string Reason, IReadOnlyList<PurchaseAmount> Purchases);

    internal sealed record PurchaseCost(Guid PurchaseId, string Reference, decimal ItemMinor, decimal AdjustmentMinor);

    // A posted receipt can have several checked-out positions from the same
    // delivery. Reconcile both amounts per delivery before combining purchases.
    internal static PurchaseCost[]? Reconcile(string currency,
        IEnumerable<(Guid DeliveryId, string? ItemCostMinor, string AdjustmentMinor)> receipts,
        IReadOnlyList<MaterialContribution> contributions)
    {
        var sources = contributions.ToLookup(row => row.DeliveryId);
        var expected = receipts.ToLookup(row => row.DeliveryId);
        if (sources.Count == 0 || sources.Count != expected.Count ||
            contributions.Any(row => !row.SourceVerified || row.Currency != currency)) return null;
        foreach (var delivery in expected)
        {
            var items = sources[delivery.Key];
            decimal cost = 0, charges = 0;
            foreach (var row in delivery)
            {
                if (FinancialMoney.Parse(row.ItemCostMinor) is not { } amount ||
                    FinancialMoney.Parse(row.AdjustmentMinor) is not { } adjustment) return null;
                cost += amount;
                charges += adjustment;
            }
            if (!items.Any() || items.Sum(r => r.ItemMinor) != cost || items.Sum(r => r.AdjustmentMinor) != charges) return null;
        }

        return contributions.GroupBy(row => row.PurchaseId).OrderBy(group => group.Key)
            .Select(group => new PurchaseCost(group.Key, group.First().Reference, group.Sum(row => row.ItemMinor),
                group.Sum(row => row.AdjustmentMinor))).ToArray();
    }

    internal static ProjectResaleAllocation Split(int saleMinor, string currency, IReadOnlyList<ProjectMaterialReceipt> receipts,
        IReadOnlyList<MaterialContribution> contributions, bool fullyHeld)
    {
        ProjectResaleAllocation Unallocated(string reason) => new(currency, saleMinor, saleMinor, reason, []);
        if (receipts.Any(r => r.ReviewQuantity > 0)) return Unallocated("review-holds");
        if (!fullyHeld || receipts.Count == 0) return Unallocated("missing-materials");
        return SplitCosts(saleMinor, currency, receipts, contributions);
    }

    internal static ProjectResaleAllocation SplitCosts(int saleMinor, string currency,
        IReadOnlyList<IMaterialCost> receipts, IReadOnlyList<MaterialContribution> contributions, bool opening = false)
    {
        var unit = FinancialMoney.Unit(currency);
        var sale = SplitMerchandise(saleMinor / unit, currency, receipts, contributions, opening);
        var rows = sale.Purchases.Select(row => new ProjectPurchaseShare(row.PurchaseId, row.Reference,
            row.MaterialMinor.ToString("0.###", CultureInfo.InvariantCulture), checked((int)(row.Share * unit)))).ToArray();
        return new(currency, saleMinor, checked((int)(sale.Unallocated * unit)), sale.Reason, rows);
    }

    // An accepted price is already in major units and may be more precise
    // than a draft price. Keep that precision through the last allocation.
    internal static Sale SplitMerchandise(decimal merchandise, string currency, IReadOnlyList<IMaterialCost> receipts,
        IReadOnlyList<MaterialContribution> contributions, bool opening)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(merchandise);
        Sale Unallocated(string reason) => new(merchandise, merchandise, reason, []);
        if (opening) return Unallocated("unverified-source");
        if (receipts.Any(r => r.Currency != currency)) return Unallocated("different-currencies");
        if (receipts.Any(r => r.ItemCostMinor is null)) return Unallocated("unknown-cost");
        if (receipts.Any(r => r.UntrackedMaterials)) return Unallocated("unverified-source");
        if (receipts.Any(r => !r.AdjustmentsComplete)) return Unallocated("incomplete-charges");

        var costs = Reconcile(currency, receipts.Select(r => (r.DeliveryId, r.ItemCostMinor, r.AdjustmentMinor)), contributions);
        if (costs is null) return Unallocated("unverified-source");
        var purchases = costs.Select(row => new { Id = row.PurchaseId, row.Reference, Cost = row.ItemMinor + row.AdjustmentMinor }).ToArray();
        if (purchases.Any(row => row.Cost < 0)) return Unallocated("negative-cost");
        if (purchases.All(row => row.Cost == 0)) return Unallocated("no-cost");
        var shares = FinancialMoney.Allocate(merchandise, purchases.Select(row => row.Cost), currency);
        if (shares is null) return Unallocated("unverified-source");
        var rows = purchases.Select((row, index) => new PurchaseAmount(row.Id, row.Reference, row.Cost, shares[index])).ToArray();
        if (rows.Sum(row => row.Share) != merchandise) throw new InvalidOperationException("Unbalanced build revenue.");
        return new(merchandise, 0, "allocated", rows);
    }
}

internal sealed partial class BuildProjects
{
    // A repaired figure carries the bag and donor receipts. A part-out with
    // more than one ancestor purchase lacks per-source monetary weights.
    // Do not infer the funding purchase from the current bin or output owner.
    private static Task<List<MaterialContribution>> MaterialSources(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid[] ids, int[] amounts, CancellationToken token) =>
        ReadMaterialSources(connection, tx, SelectedMaterials, token, ids, amounts);

    private static Task<List<MaterialContribution>> ReadMaterialSources(NpgsqlConnection connection, NpgsqlTransaction tx,
        string selection, CancellationToken token, params object[] parameters) =>
        Rows(connection, tx, selection + """
            , sources AS (
                SELECT s.id,coalesce(f.source_delivery_id,s.id) origin,coalesce(f.basis_slots,s.slots) slots
                FROM selected s
                LEFT JOIN brickvault.figure_repairs r ON r.output_delivery_id=s.id
                LEFT JOIN brickvault.figure_consumption f ON f.repair_id=r.id
                WHERE s.units>0
            ), basis AS (
                SELECT s.id,d.purchase_id,
                    sum(brickvault.basis_slot_amount(s.slots,d.quantity,p.known_item_cost_minor,d.item_cost_extra_digits)) AS cost,
                    bool_and(p.known_item_cost_minor IS NOT NULL AND NOT EXISTS (
                        SELECT FROM brickvault.financial_layer_purchases a
                        WHERE a.delivery_id=d.id AND a.purchase_id<>d.purchase_id
                    )) AS verified
                FROM sources s JOIN brickvault.deliveries d ON d.id=s.origin
                JOIN brickvault.financial_receipt_precision p ON p.delivery_id=d.id
                GROUP BY s.id,d.purchase_id
            ), adjustments AS (
                SELECT s.id,l.purchase_id,sum(brickvault.basis_slot_amount(s.slots,l.slot_denominator,l.slot_amount)) AS cost
                FROM selected s JOIN brickvault.financial_cost_layers l ON l.delivery_id=s.id
                GROUP BY s.id,l.purchase_id
            )
            SELECT coalesce(b.id,a.id),p.id,p.reference,p.currency,coalesce(b.cost,0),coalesce(a.cost,0)::numeric,coalesce(b.verified,false)
            FROM basis b FULL JOIN adjustments a USING(id,purchase_id)
            JOIN brickvault.purchases p ON p.id=coalesce(b.purchase_id,a.purchase_id)
            """, r => new MaterialContribution(r.GetGuid(0), r.GetGuid(1), r.GetString(2), r.GetString(3),
                r.GetDecimal(4), r.GetDecimal(5), r.GetBoolean(6)), token, parameters);
}
