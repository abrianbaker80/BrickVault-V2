using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectPurchaseShare(Guid PurchaseId, string PurchaseReference, string MaterialMinor, int ShareMinor);
internal sealed record ProjectResaleAllocation(string Currency, int SaleMinor, int UnallocatedMinor, string Reason,
    IReadOnlyList<ProjectPurchaseShare> Purchases);

internal sealed record MaterialContribution(Guid DeliveryId, Guid PurchaseId, string Reference, string Currency,
    decimal ItemMinor, decimal AdjustmentMinor, bool SourceVerified);

// One weight per source purchase, independent of bins, quantity and the order in
// which materials were received. Use the same cumulative boundaries as M6.
internal static class BuildRevenue
{
    internal static ProjectResaleAllocation Split(int saleMinor, string currency, IReadOnlyList<ProjectMaterialReceipt> receipts,
        IReadOnlyList<MaterialContribution> contributions, bool fullyHeld)
    {
        ProjectResaleAllocation Unallocated(string reason) => new(currency, saleMinor, saleMinor, reason, []);
        if (receipts.Any(r => r.ReviewQuantity > 0)) return Unallocated("review-holds");
        if (!fullyHeld || receipts.Count == 0) return Unallocated("missing-materials");
        if (receipts.Any(r => r.Currency != currency)) return Unallocated("different-currencies");
        if (receipts.Any(r => r.ItemCostMinor is null)) return Unallocated("unknown-cost");
        if (receipts.Any(r => r.UntrackedMaterials)) return Unallocated("unverified-source");
        if (receipts.Any(r => !r.AdjustmentsComplete)) return Unallocated("incomplete-charges");

        var sources = contributions.ToLookup(row => row.DeliveryId);
        if (sources.Count != receipts.Count || contributions.Any(row => !row.SourceVerified || row.Currency != currency))
            return Unallocated("unverified-source");
        foreach (var receipt in receipts)
        {
            var items = sources[receipt.DeliveryId];
            if (!items.Any() || items.Sum(r => r.ItemMinor) != FinancialMoney.Parse(receipt.ItemCostMinor) ||
                items.Sum(r => r.AdjustmentMinor) != FinancialMoney.Parse(receipt.AdjustmentMinor))
                return Unallocated("unverified-source");
        }

        var purchases = contributions.GroupBy(row => row.PurchaseId).OrderBy(group => group.Key)
            .Select(group => new { Id = group.Key, group.First().Reference, Cost = group.Sum(row => row.ItemMinor + row.AdjustmentMinor) })
            .ToArray();
        if (purchases.Any(row => row.Cost < 0)) return Unallocated("negative-cost");
        if (purchases.All(row => row.Cost == 0)) return Unallocated("no-cost");
        var unit = FinancialMoney.Unit(currency);
        var shares = FinancialMoney.Allocate(saleMinor / unit, purchases.Select(row => row.Cost), currency);
        if (shares is null) return Unallocated("unverified-source");
        var rows = purchases.Select((row, index) => new ProjectPurchaseShare(row.Id, row.Reference,
            row.Cost.ToString("0.###", CultureInfo.InvariantCulture), checked((int)(shares[index] * unit)))).ToArray();
        if (rows.Sum(row => row.ShareMinor) != saleMinor) throw new InvalidOperationException("Unbalanced build revenue.");
        return new(currency, saleMinor, 0, "allocated", rows);
    }
}

internal sealed partial class BuildProjects
{
    // A repaired figure carries the bag and donor receipts. A part-out with
    // more than one ancestor purchase lacks per-source monetary weights.
    // Do not infer the funding purchase from the current bin or output owner.
    private static Task<List<MaterialContribution>> MaterialSources(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid[] ids, int[] amounts, CancellationToken token) =>
        Rows(connection, tx, SelectedMaterials + """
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
                r.GetDecimal(4), r.GetDecimal(5), r.GetBoolean(6)), token, ids, amounts);
}
