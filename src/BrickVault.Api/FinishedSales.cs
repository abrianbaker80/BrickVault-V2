using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private sealed record Shipment(Guid Pack, Guid Position, Guid Project, long Order, int Revision,
        Guid Parcel, long Lot, DateTime At, decimal Amount, string Currency);
    private sealed record Charge(Guid Id, Guid Component, Guid Purchase, string Currency, DateTime Effective,
        DateTime Recorded, decimal? Residual, bool Allocation)
    {
        // No adjustment can precede the finished sale. A backdated entry
        // learned after shipment is a separate difference, even on day one.
        internal bool Original(DateTime handoff) => Recorded <= handoff && Effective <= handoff;
        internal DateTime ApplyAt(DateTime handoff) => Effective > handoff ? Effective : handoff;
    }
    private sealed record UsedCharge(Guid Allocation, Guid Delivery, decimal? Minor);
    internal sealed record SplitAt(DateTime At, DateTime Recorded, Guid Cause, BuildRevenue.Sale Sale);
    private sealed record FinishedHistory(FinancialFact Line, List<SplitAt> Splits, bool MissingBasis);
    private sealed record SaleHistory(List<FinishedHistory> Units, List<FinancialFact> Direct, List<FinancialFact> Attributed);

    // A purchase and the explicitly unallocated bucket participate in exactly
    // the same subtraction. Never round a signed adjustment independently.
    internal static IEnumerable<(Guid? Purchase, decimal Amount)> Difference(
        IEnumerable<(Guid? Purchase, decimal Amount)> before, IEnumerable<(Guid? Purchase, decimal Amount)> after)
    {
        var changes = after.Concat(before.Select(row => (row.Purchase, Amount: -row.Amount)))
            .GroupBy(row => row.Purchase).OrderBy(group => group.Key)
            .Select(group => (Purchase: group.Key, Amount: group.Sum(row => row.Amount)))
            .Where(row => row.Amount != 0).ToArray();
        if (changes.Sum(row => row.Amount) != 0) throw new InvalidOperationException("Unbalanced finished sale correction.");
        return changes;
    }

    private static IEnumerable<(Guid? Purchase, decimal Amount)> Shares(BuildRevenue.Sale sale) =>
        sale.Purchases.Count == 0 ? [(null, sale.Unallocated)] :
            sale.Purchases.Select(row => ((Guid?)row.PurchaseId, row.Share));

    private static async Task<SaleHistory> FinishedSales(NpgsqlConnection c, NpgsqlTransaction tx,
        DateTime start, DateTime end, long[] relevantOrders, CancellationToken token)
    {
        var history = new SaleHistory([], [], []);
        var shipments = await Rows(c, tx, """
            WITH changed_purchases AS (
                SELECT purchase_id FROM brickvault.financial_invoice_components WHERE effective_at >= $2 AND effective_at < $1
                UNION SELECT purchase_id FROM brickvault.financial_component_allocations WHERE effective_at >= $2 AND effective_at < $1
            ), affected AS (
                SELECT DISTINCT sh.order_id
                FROM brickvault.finished_shipments sh
                JOIN brickvault.project_consumption_inputs i ON i.command_id=sh.position_id
                JOIN brickvault.financial_layer_purchases p USING(delivery_id)
                JOIN changed_purchases x ON x.purchase_id=p.purchase_id
            )
            SELECT s.pack_id,s.position_id,u.project_id,s.order_id,e.order_revision,s.parcel_id,s.inventory_id,
                   e.recorded_at,line->>'unitPrice',line->>'currencyCode'
            FROM brickvault.finished_shipments s
            JOIN brickvault.fulfillment_events e ON e.id=s.handoff_id
            JOIN brickvault.project_consumptions u ON u.command_id=s.position_id
            JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
            JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=s.inventory_id::text
            WHERE e.recorded_at<$1 AND (s.order_id=ANY($3) OR s.order_id IN (SELECT order_id FROM affected))
            ORDER BY e.recorded_at,s.pack_id
            """, r => new Shipment(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetInt64(3),r.GetInt32(4),
                r.GetGuid(5),r.GetInt64(6),r.GetDateTime(7),Extended(Parse(r.GetString(8)),1) ??
                    throw new InvalidOperationException("Unverified finished shipment price."),r.GetString(9)),token,end,start,relevantOrders);
        foreach (var shipment in shipments)
            await AddFinishedSale(c, tx, shipment, start, end, history, token);
        return history;
    }

    private static async Task AddFinishedSale(NpgsqlConnection c, NpgsqlTransaction tx, Shipment s, DateTime start, DateTime end,
        SaleHistory history, CancellationToken token)
    {
        var line = new FinancialFact("merchandise", "realized", s.At, "carrier-handoff", s.Currency, s.Amount, s.Pack,
            "Accepted finished unit at carrier handoff", OrderId: Id(s.Order), OrderRevision: s.Revision,
            PositionId: s.Position, ParcelId: s.Parcel, InventoryId: Id(s.Lot), Quantity: 1) { FinishedPackId=s.Pack };
        var (use, sources) = await BuildProjects.ShippedMaterials(c, tx, s.Project, s.Position, token);
        var openings = use.OpeningMaterials ?? [];
        var charges = await Rows(c, tx, """
            WITH origins AS (
                SELECT DISTINCT p.purchase_id FROM brickvault.project_consumption_inputs i
                JOIN brickvault.financial_layer_purchases p USING(delivery_id) WHERE i.command_id=$1
            )
            SELECT i.id,i.id,i.purchase_id,i.currency,i.effective_at,i.recorded_at,i.amount_minor,false
            FROM brickvault.financial_invoice_components i JOIN origins USING(purchase_id)
            WHERE i.effective_at<$2
            UNION ALL
            SELECT a.allocation_id,a.component_id,a.purchase_id,a.currency,a.effective_at,a.recorded_at,-a.amount_minor,true
            FROM brickvault.financial_component_allocations a JOIN origins USING(purchase_id)
            WHERE a.effective_at<$2
            """, r => new Charge(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),r.GetDateTime(4),
                r.GetDateTime(5),Optional<decimal>(r,6),r.GetBoolean(7)),token,s.Position,end);
        var applied = (await Rows(c, tx, """
            SELECT l.allocation_id,l.delivery_id,
                brickvault.basis_slot_amount(i.basis_slots,l.slot_denominator,l.slot_amount)::numeric
            FROM brickvault.project_consumption_inputs i JOIN brickvault.financial_cost_layers l USING(delivery_id)
            WHERE i.command_id=$1
            """, r => new UsedCharge(r.GetGuid(0),r.GetGuid(1),Optional<decimal>(r,2)),token,s.Position))
            .ToLookup(row => row.Allocation);

        // One physical cost fact for the unit. A distinct attribution fact
        // carries each proven purchase cost without manufacturing shipments.
        var materials = use.Materials.Select(m => (m.Currency, Cost: Parse(m.ItemCostMinor)))
            .Concat(openings.Select(m => (m.Currency, Cost: Parse(m.ItemCostMinor)))).ToArray();
        var incomplete = materials.Any(m => !m.Cost.HasValue) || use.Materials.Any(m => m.UntrackedMaterials);
        if (s.At >= start)
        {
            history.Direct.Add(line);
            foreach (var group in materials.GroupBy(m => m.Currency).OrderBy(g => g.Key,StringComparer.Ordinal))
            {
                var amount = group.Any(m => !m.Cost.HasValue) ? null : Receipt(group.Sum(m => m.Cost), group.Key);
                history.Direct.Add(line with { Kind="cost-of-goods", Currency=group.Key, Amount=-amount,
                    Quantity=group.Key==s.Currency ? 1 : 0, Evidence="Original material cost of the shipped build" });
            }
            if (materials.All(m => m.Currency != s.Currency))
                history.Direct.Add(line with { Kind="cost-of-goods", Amount=null, Evidence="Material cost is in a different currency" });
            foreach (var source in sources.Where(m => m.SourceVerified).GroupBy(m => (m.PurchaseId,m.Currency)))
                history.Attributed.Add(line with { Kind="cost-of-goods", Basis="allocated", PurchaseId=source.Key.PurchaseId,
                    Currency=source.Key.Currency, Amount=-Receipt(source.Sum(m => m.ItemMinor), source.Key.Currency),
                    Quantity=null, Evidence="Original consumed receipt costs for the shipped build" });
        }
        var adjustments = new Dictionary<(Guid Delivery,Guid Purchase),decimal>();
        var residuals = new Dictionary<Guid,decimal?>();
        var missing = false;
        void Apply(Charge charge)
        {
            residuals[charge.Component] = residuals.GetValueOrDefault(charge.Component,0m) + charge.Residual;
            if (!charge.Allocation) return;
            foreach (var cost in applied[charge.Id])
            {
                if (cost.Minor is null) missing = true;
                var key = (cost.Delivery,charge.Purchase);
                adjustments[key] = adjustments.GetValueOrDefault(key) + cost.Minor.GetValueOrDefault();
                var at = charge.ApplyAt(s.At);
                if (at >= start && cost.Minor != 0)
                    history.Direct.Add(line with { Kind="landed-cost-adjustment", OccurredAt=at,
                        DateBasis=charge.Original(s.At) ? "custody-event" : "invoice-adjustment",
                        EvidenceId=charge.Id, ExternalReference=s.Pack.ToString(), PurchaseId=charge.Purchase,
                        DeliveryId=cost.Delivery, Amount=-Receipt(cost.Minor,charge.Currency), Currency=charge.Currency,
                        Quantity=null, Evidence="Supplier adjustment on consumed material slots" });
            }
        }
        bool IncompleteCharges() => missing || residuals.Values.Any(value => value != 0);
        BuildRevenue.Sale Current()
        {
            var parts = sources.Select(m => m with {
                AdjustmentMinor=adjustments.GetValueOrDefault((m.DeliveryId,m.PurchaseId)) }).ToArray();
            var seen = new HashSet<Guid>();
            var basis = use.Materials.Select(m => m with {
                AdjustmentsComplete=!IncompleteCharges(),
                AdjustmentMinor=seen.Add(m.DeliveryId) ?
                    adjustments.Where(p => p.Key.Delivery == m.DeliveryId).Sum(p => p.Value).ToString(CultureInfo.InvariantCulture) : "0"
            }).ToArray();
            return BuildRevenue.SplitMerchandise(s.Amount,s.Currency,basis,parts,openings.Count>0);
        }
        foreach (var charge in charges.Where(x => x.Original(s.At))) Apply(charge);
        var prior = Current();
        var splits = new List<SplitAt> { new(s.At,s.At,s.Pack,prior) };
        void Attribute(Guid? purchase, decimal amount, SplitAt split, bool original)
        {
            if (split.At < start) return;
            history.Attributed.Add(line with { Basis=purchase.HasValue ? "allocated" : "unallocated",
                PurchaseId=purchase, Amount=amount, OccurredAt=split.At, Quantity=null,
                DateBasis=original ? "carrier-handoff" : "invoice-adjustment",
                ExternalReference=split.Cause.ToString(),
                Evidence=original ? "Finished sale by material cost · "+split.Sale.Reason :
                    "Dated difference in finished sale by material cost · "+split.Sale.Reason });
        }
        foreach (var share in Shares(prior)) Attribute(share.Purchase,share.Amount,splits[0],true);
        foreach (var change in charges.Where(x => !x.Original(s.At))
            .GroupBy(x => (At:x.ApplyAt(s.At),x.Recorded,x.Id)).OrderBy(g=>g.Key.At).ThenBy(g=>g.Key.Recorded).ThenBy(g=>g.Key.Id))
        {
            foreach (var charge in change) Apply(charge);
            var next = Current();
            var split = new SplitAt(change.Key.At,change.Key.Recorded,change.Key.Id,next);
            foreach (var diff in Difference(Shares(prior),Shares(next))) Attribute(diff.Purchase,diff.Amount,split,false);
            splits.Add(split);
            prior = next;
        }
        history.Units.Add(new(line,splits,incomplete || IncompleteCharges()));
    }
}

internal sealed partial class BuildProjects
{
    internal static async Task<(ProjectUseEvidence Use, List<MaterialContribution> Sources)> ShippedMaterials(
        NpgsqlConnection c, NpgsqlTransaction tx, Guid project, Guid position, CancellationToken token)
    {
        var use = await ReadUseEvidence(c, tx, project, position, token, includeSources:false);
        var sources = await PostedContributions(c, tx, position, token);
        return (use,sources);
    }
}
