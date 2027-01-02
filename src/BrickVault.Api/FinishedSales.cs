using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private sealed record Shipment(Guid Pack, Guid Position, Guid Project, long Order, int Revision,
        Guid Parcel, long Lot, DateTime At, decimal Amount, string Currency, FinishedReturn? Return);
    private sealed record FinishedReturn(Guid Id, DateTime At);
    private sealed record Charge(Guid Id, Guid Component, Guid Purchase, string Currency, DateTime Effective,
        DateTime Recorded, decimal? Residual, bool Allocation)
    {
        // No adjustment can precede the finished sale. A backdated entry
        // learned after shipment is a separate difference, even on day one.
        internal bool Original(DateTime handoff) => Recorded <= handoff && Effective <= handoff;
        internal DateTime ApplyAt(DateTime handoff) => Effective > handoff ? Effective : handoff;
    }
    private sealed record UsedCharge(Guid Allocation, Guid Delivery, decimal? Minor, string Slots);
    internal sealed record SplitAt(DateTime At, DateTime Recorded, Guid Cause, Distribution Value);
    internal sealed record Distribution(string Reason, IReadOnlyList<(Guid? Purchase, decimal Amount)> Amounts);
    internal sealed record Change<T>(DateTime At, DateTime Recorded, Guid Cause, T Value);

    // Record time determines what was known when we posted each difference.
    // Effective time determines which reporting periods that difference affects.
    // A backdated entry can touch several existing boundaries. Preserve their
    // prior postings and add only the change to the difference at each one.
    internal static List<SplitAt> Schedule<T>(DateTime at, Guid id, IEnumerable<Change<T>> changes,
        Func<IEnumerable<T>,Distribution> project)
    {
        var known = new List<Change<T>>();
        var first = project([]);
        var entries = new List<SplitAt> { new(at,at,id,first) };
        var levels = new SortedList<DateTime,Distribution> { [at]=first };
        foreach (var group in changes.GroupBy(c=>(c.Recorded,c.Cause)).OrderBy(g=>g.Key.Recorded).ThenBy(g=>g.Key.Cause))
        {
            known.AddRange(group);
            var dates = group.Select(c=>c.At).Distinct().Order().ToArray();
            foreach (var day in dates)
            {
                if (day<at) throw new InvalidOperationException("An adjustment precedes its original entry.");
                if (levels.ContainsKey(day)) continue;
                levels.Add(day,first);
                levels[day]=levels.Values[levels.IndexOfKey(day)-1];
            }
            (Guid? Purchase,decimal Amount)[] previous = [];
            for (var i=levels.IndexOfKey(dates[0]);i<levels.Count;i++)
            {
                var day=levels.Keys[i];
                var current=project(known.Where(c=>c.At<=day).Select(c=>c.Value));
                var delta=Difference(levels[day].Amounts,current.Amounts).ToArray();
                var posting=Difference(previous,delta).ToArray();
                if (posting.Length>0)
                    entries.Add(new(day,group.Key.Recorded,group.Key.Cause,new(current.Reason,posting)));
                levels[day]=current;
                previous=delta;
            }
        }
        return entries;
    }
    private sealed record FinishedHistory(FinancialFact Line, List<SplitAt> Splits, bool MissingBasis, string[] Currencies);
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
                UNION SELECT order_id FROM brickvault.finished_returns WHERE received_at >= $2 AND received_at < $1
            )
            SELECT s.pack_id,s.position_id,u.project_id,s.order_id,e.order_revision,s.parcel_id,s.inventory_id,
                   e.recorded_at,line->>'unitPrice',line->>'currencyCode',returned.id,returned.received_at
            FROM brickvault.finished_shipments s
            JOIN brickvault.fulfillment_events e ON e.id=s.handoff_id
            JOIN brickvault.project_consumptions u ON u.command_id=s.position_id
            JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
            JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line ON line->>'inventoryId'=s.inventory_id::text
            LEFT JOIN brickvault.finished_returns returned ON returned.pack_id=s.pack_id AND returned.received_at<$1
            WHERE e.recorded_at<$1 AND (s.order_id=ANY($3) OR s.order_id IN (SELECT order_id FROM affected))
            ORDER BY e.recorded_at,s.pack_id
            """, r => new Shipment(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetInt64(3),r.GetInt32(4),
                r.GetGuid(5),r.GetInt64(6),r.GetDateTime(7),Extended(Parse(r.GetString(8)),1) ??
                    throw new InvalidOperationException("Unverified finished shipment price."),r.GetString(9),
                r.IsDBNull(10) ? null : new FinishedReturn(r.GetGuid(10),r.GetDateTime(11))),token,end,start,relevantOrders);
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
                brickvault.basis_slot_amount(i.basis_slots,l.slot_denominator,l.slot_amount)::numeric,i.basis_slots::text
            FROM brickvault.project_consumption_inputs i JOIN brickvault.financial_cost_layers l USING(delivery_id)
            WHERE i.command_id=$1
            """, r => new UsedCharge(r.GetGuid(0),r.GetGuid(1),Optional<decimal>(r,2),r.GetString(3)),token,s.Position))
            .ToLookup(row => row.Allocation);

        var materials = use.Materials.Select(m => (m.Currency, Cost: Parse(m.ItemCostMinor)))
            .Concat(openings.Select(m => (m.Currency, Cost: Parse(m.ItemCostMinor)))).ToArray();
        var incomplete = materials.Any(m => !m.Cost.HasValue) || use.Materials.Any(m => m.UntrackedMaterials);
        var currencies = materials.Select(m=>m.Currency).Distinct().ToArray();
        var complete = !incomplete && currencies.Length==1 && currencies[0]==s.Currency;
        if (s.At >= start)
        {
            history.Direct.Add(line);
            AddFinishedBasis(history,line with { Kind="cost-of-goods" },materials,sources,complete);
        }
        if (s.Return is { } returned && returned.At >= start)
            AddFinishedBasis(history,line with { Kind="cost-of-goods-return", DateBasis="physical-return",
                EvidenceId=returned.Id, OccurredAt=returned.At },materials,sources,complete);

        foreach (var charge in charges.Where(x=>x.Allocation))
        {
            foreach (var (at,sign) in FinishedLandedCostMoments(s.At,s.Return?.At,charge.Effective).Where(x=>x.At>=start))
            {
                var reversing = sign > 0;
                foreach (var cost in applied[charge.Id].Where(x=>x.Minor!=0))
                    history.Direct.Add(line with { Kind="landed-cost-adjustment", OccurredAt=at,
                        DateBasis=reversing || charge.Original(s.At) ? "custody-event" : "invoice-adjustment",
                        EvidenceId=charge.Id, ExternalReference=(reversing ? s.Return!.Id : s.Pack).ToString(),
                        PurchaseId=charge.Purchase, DeliveryId=cost.Delivery, Amount=sign*Receipt(cost.Minor,charge.Currency),
                        Currency=charge.Currency, Quantity=null, Slots=reversing ? cost.Slots : null,
                        Evidence=reversing ? "Supplier adjustment reversed on original returned material slots" :
                            "Supplier adjustment on consumed material slots" });
            }
        }

        var original=charges.Where(x=>x.Original(s.At)).ToArray();
        bool MissingCharges(IEnumerable<Charge> active) =>
            active.GroupBy(x=>x.Component).Any(group=>group.Any(x=>!x.Residual.HasValue) || group.Sum(x=>x.Residual)!=0) ||
            active.Any(x=>x.Allocation && applied[x.Id].Any(row=>!row.Minor.HasValue));
        Distribution Project(IEnumerable<Charge> subsequent)
        {
            var active = original.Concat(subsequent).ToArray();
            var adjustments=active.Where(x=>x.Allocation)
                .SelectMany(x=>applied[x.Id].Select(row=>(row.Delivery,x.Purchase,Minor:row.Minor.GetValueOrDefault())))
                .ToArray();
            var assignments=adjustments.GroupBy(x=>(x.Delivery,x.Purchase)).ToDictionary(g=>g.Key,g=>g.Sum(x=>x.Minor));
            var deliveries=adjustments.GroupBy(x=>x.Delivery).ToDictionary(g=>g.Key,g=>g.Sum(x=>x.Minor));
            var complete=!MissingCharges(active);
            var parts = sources.Select(m => m with {
                AdjustmentMinor=assignments.GetValueOrDefault((m.DeliveryId,m.PurchaseId)) }).ToArray();
            // Reconciliation totals each delivery once across all consumed positions.
            var basis = use.Materials.Select(m => m with {
                AdjustmentsComplete=complete,
                AdjustmentMinor=deliveries.Remove(m.DeliveryId,out var amount) ?
                    amount.ToString(CultureInfo.InvariantCulture) : "0"
            }).ToArray();
            var sale=BuildRevenue.SplitMerchandise(s.Amount,s.Currency,basis,parts,openings.Count>0);
            return new(sale.Reason,Shares(sale).ToArray());
        }
        var splits=Schedule(s.At,s.Pack,charges.Where(x=>!x.Original(s.At))
            .Select(x=>new Change<Charge>(x.ApplyAt(s.At),x.Recorded,x.Id,x)),Project);
        foreach (var split in splits.Where(x=>x.At>=start))
        {
            var initial=ReferenceEquals(split,splits[0]);
            foreach (var row in split.Value.Amounts)
                history.Attributed.Add(line with { Basis=row.Purchase.HasValue ? "allocated" : "unallocated",
                    PurchaseId=row.Purchase, Amount=row.Amount, OccurredAt=split.At, Quantity=null,
                    DateBasis=initial ? "carrier-handoff" : "invoice-adjustment",
                    ExternalReference=split.Cause.ToString(),
                    Evidence=(initial ? "Finished sale by material cost · " : "Dated difference in finished sale by material cost · ")+split.Value.Reason });
        }
        // Supplier documents still inform the sale attribution independently of
        // physical custody. Only sold-cost coverage stops at the physical return.
        var soldCharges = s.Return is { } receipt ? charges.Where(charge=>charge.Effective<=receipt.At) : charges;
        history.Units.Add(new(line,splits,incomplete || MissingCharges(soldCharges),currencies));
    }

    // The whole build returns together. Apply a backdated charge to the
    // original sold slots if effective during custody, then reverse it at
    // receipt. Charges effective afterward belong to on-hand valuation.
    internal static IEnumerable<(DateTime At,int Sign)> FinishedLandedCostMoments(
        DateTime handoff, DateTime? returned, DateTime effective)
    {
        if (returned is { } receipt && effective>receipt) yield break;
        yield return (effective>handoff ? effective : handoff,-1);
        if (returned.HasValue) yield return (returned.Value,1);
    }

    private static void AddFinishedBasis(SaleHistory history, FinancialFact movement,
        (string Currency,decimal? Cost)[] materials, IReadOnlyList<MaterialContribution> sources, bool complete)
    {
        var returning = movement.Kind == "cost-of-goods-return";
        var sign = returning ? 1 : -1;
        var subject = returning ? "returned build" : "shipped build";
        // One quantity on the order currency, even if the amounts require
        // multiple rows. Unknown materials never erase a verified component.
        if (!complete)
            history.Direct.Add(movement with { Amount=null, Evidence="Unit basis is incomplete or spans different currencies" });
        foreach (var group in materials.GroupBy(m=>m.Currency).OrderBy(g=>g.Key,StringComparer.Ordinal))
        {
            var amount = Known(group.Select(m=>m.Cost));
            if (amount.HasValue)
                history.Direct.Add(movement with { Currency=group.Key, Amount=sign*Receipt(amount,group.Key),
                    Quantity=complete ? 1 : 0, Evidence="Known material cost of the "+subject });
            var attributed = 0m;
            foreach (var source in sources.Where(m=>m.Currency==group.Key && m.SourceVerified)
                .GroupBy(m=>m.PurchaseId).OrderBy(g=>g.Key))
            {
                var cost=source.Sum(m=>m.ItemMinor);
                attributed+=cost;
                history.Attributed.Add(movement with { Basis="allocated", PurchaseId=source.Key,
                    Currency=source.Key.Currency, Amount=sign*Receipt(cost,source.Key.Currency),
                    Quantity=null, Evidence="Original consumed receipt costs for the "+subject });
            }
            if (amount>attributed || group.Any(m=>!m.Cost.HasValue))
                history.Attributed.Add(movement with { Basis="unallocated", Currency=group.Key,
                    Amount=amount>attributed ? sign*Receipt(amount-attributed,group.Key) : null,
                    Quantity=null, Evidence="Material cost without a verified source purchase" });
        }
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
