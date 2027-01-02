using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private sealed record FinancialCoverage(string OrderId, string? Currency, bool MarketplaceFee, bool PaymentFee,
        string? LastRefund, bool Handed, bool MissingBasis,bool CrossCurrency);

    private static Task<List<FinancialCoverage>> Coverage(NpgsqlConnection c, NpgsqlTransaction tx, long[] orders,
        DateTime end, CancellationToken token) => Rows(c, tx, """
        WITH operating AS (
            SELECT order_id,currency::text FROM brickvault.financial_order_custody WHERE order_id=ANY($1) AND recorded_at<$2
            UNION SELECT m.order_id,line->>'currencyCode'
                FROM brickvault.financial_order_custody m
                JOIN brickvault.sim_order_revisions r ON r.order_id=m.order_id AND r.revision=m.order_revision
                LEFT JOIN LATERAL(SELECT line FROM jsonb_array_elements(r.evidence->'lines') line
                    WHERE line->>'inventoryId'=m.inventory_id::text) observed ON true
                WHERE m.order_id=ANY($1) AND m.shipped AND m.recorded_at<$2
            UNION SELECT s.order_id,r.evidence->'cost'->>'currencyCode'
                FROM brickvault.finished_shipments s
                JOIN brickvault.fulfillment_events e ON e.id=s.handoff_id
                JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
                WHERE s.order_id=ANY($1) AND e.recorded_at<$2
            UNION SELECT i.order_id,i.currency FROM brickvault.financial_settlement_entries i
                WHERE i.order_id=ANY($1) AND i.effective_date<($2 AT TIME ZONE 'UTC')::date AND i.kind<>'pass-through'
            UNION SELECT i.order_id,i.currency FROM brickvault.fulfillment_refund_reviews i
                WHERE i.order_id=ANY($1) AND i.recorded_at<$2 AND i.status='observed'
            UNION SELECT h.order_id,p.currency FROM brickvault.financial_order_handoffs h
                JOIN brickvault.fulfillment_shipping_documents d ON d.id=h.document_id
                JOIN brickvault.fulfillment_postage p ON p.id=d.postage_id WHERE h.order_id=ANY($1) AND h.recorded_at<$2
        ), currencies AS (
            SELECT order_id,currency FROM operating
            UNION SELECT i.order_id,i.currency FROM brickvault.financial_settlement_entries i
                WHERE i.order_id=ANY($1) AND i.effective_date<($2 AT TIME ZONE 'UTC')::date
        )
        SELECT currencies.order_id,currencies.currency,
            EXISTS(SELECT FROM brickvault.financial_settlement_entries i WHERE i.order_id=currencies.order_id
                AND i.kind='marketplace-fee' AND i.effective_date<($2 AT TIME ZONE 'UTC')::date),
            EXISTS(SELECT FROM brickvault.financial_settlement_entries i WHERE i.order_id=currencies.order_id
                AND i.kind='payment-fee' AND i.effective_date<($2 AT TIME ZONE 'UTC')::date),
            (SELECT status FROM brickvault.fulfillment_refund_reviews i WHERE i.order_id=currencies.order_id
                AND i.recorded_at<$2 ORDER BY i.sequence_no DESC LIMIT 1),
            EXISTS(SELECT FROM brickvault.financial_order_handoffs m WHERE m.order_id=currencies.order_id AND m.recorded_at<$2),
            EXISTS(SELECT FROM brickvault.financial_order_custody m
                WHERE m.order_id=currencies.order_id AND m.currency=currencies.currency AND m.recorded_at<$2
                AND (m.item_cost_minor IS NULL OR EXISTS(
                    SELECT FROM brickvault.financial_invoice_components i
                    LEFT JOIN LATERAL (SELECT sum(a.amount_minor) amount FROM brickvault.financial_component_allocations a
                        WHERE a.component_id=i.id AND a.effective_at<$2) assigned ON true
                    WHERE i.purchase_id IN (SELECT origin.purchase_id FROM brickvault.financial_layer_purchases origin
                        WHERE origin.delivery_id=m.delivery_id) AND i.effective_at<$2
                    AND (i.amount_minor IS NULL OR i.amount_minor<>coalesce(assigned.amount,0)))
                    OR EXISTS(SELECT FROM brickvault.financial_cost_layers l
                        JOIN brickvault.financial_component_allocations a USING(allocation_id)
                        WHERE l.delivery_id=m.delivery_id AND l.slot_amount IS NULL AND a.effective_at<$2))),
            EXISTS(SELECT FROM operating o WHERE o.order_id=currencies.order_id AND o.currency IS DISTINCT FROM currencies.currency)
        FROM currencies
        """, r => new FinancialCoverage(Id(r.GetInt64(0)), String(r,1), r.GetBoolean(2), r.GetBoolean(3), String(r,4),
            r.GetBoolean(5),r.GetBoolean(6),r.GetBoolean(7)), token, orders, end);

    private static bool Cost(string kind) => kind is "cost-of-goods" or "cost-of-goods-return" or "landed-cost-adjustment";
    private static bool Revenue(string kind) => kind is "merchandise" or "seller-shipping" or "seller-other";

    private static List<FinancialOrderTotal> OrderTotals(List<FinancialFact> facts,List<FinancialCoverage> coverage,List<FinancialFact> commercial)
    {
        var states = coverage.ToDictionary(row => (row.OrderId,row.Currency));
        var terms = commercial.ToLookup(row=>(row.OrderId,row.Currency));
        var confirmedCoupons = commercial.Where(f=>f.Kind=="discount-confirmed")
            .Select(f=>f.EvidenceId).ToHashSet();
        var result = new List<FinancialOrderTotal>();
        foreach (var group in facts.Where(f => f.OrderId is not null).GroupBy(f => (OrderId:f.OrderId!, f.Currency)))
        {
            // A no-refund review is coverage evidence and does not create a currencyless total row.
            if (!group.Any(f => f.Basis != "coverage")) continue;
            states.TryGetValue(group.Key, out var state);
            var amounts = new Amounts(group);
            var missing = new List<string>();
            var operating = group.Any(f=>f.Basis is "realized" or "observed");
            var orderTerms = terms[group.Key].ToArray();
            if (group.Key.Currency is null) missing.Add("currency");
            if (operating && state?.Handed != true) missing.Add("carrier-handoff");
            if (operating && state?.MarketplaceFee != true) missing.Add("marketplace-fee");
            if (operating && state?.PaymentFee != true) missing.Add("payment-fee");
            if (operating && state?.LastRefund is null or "review") missing.Add("refund-review");
            if (state?.MissingBasis == true || group.Any(f => Cost(f.Kind) && !f.Amount.HasValue)) missing.Add("cost-basis");
            if (group.Any(f => f.Kind == "merchandise" && !f.Amount.HasValue)) missing.Add("merchandise");
            if (group.Any(f => f.Kind == "postage" && !f.Amount.HasValue)) missing.Add("postage");
            if (operating && state?.Handed == true && (orderTerms.Length==0 ||
                orderTerms.Any(f => f.Kind is "seller-shipping" or "discount" or "order-line-reconciliation" && !f.Amount.HasValue)))
                missing.Add("order-terms");
            if (orderTerms.Any(f => f.Kind == "discount" && f.Amount is not null and not 0 && f.Basis != "realized" &&
                !confirmedCoupons.Contains(f.EvidenceId)))
                missing.Add("discount-treatment");
            if (orderTerms.Any(f=>f.Kind=="order-gross-reconciliation" && f.Amount!=0))
                missing.Add("order-gross-reconciliation");
            if (orderTerms.Any(f => f.Kind.StartsWith("order-",StringComparison.Ordinal) && f.Amount is not null and not 0 &&
                f.Kind is not ("order-subtotal" or "order-grand-total" or "order-gross-reconciliation")))
                missing.Add("unclassified-order-charges");
            if (operating && state?.CrossCurrency==true) missing.Add("cross-currency");
            var refund = amounts.Sum("refund");
            if (operating && !refund.HasValue && state?.LastRefund == "no-refund" && group.Key.Currency is not null) refund = 0;
            result.Add(new(group.Key.OrderId, group.Key.Currency, amounts.Sum("merchandise"), amounts.Match(Revenue),
                amounts.Sum("discount"), amounts.Match(Fee), amounts.Sum("postage"), refund, amounts.Match(Cost),
                Known(group.Where(f => f.Basis=="pass-through").Select(f => f.Amount)), amounts.Contribution,
                amounts.Quantity("cost-of-goods"), amounts.Quantity("cost-of-goods-return"), amounts.KnownBasis, missing));
        }
        return result.OrderBy(row => row.OrderId.Length).ThenBy(row => row.OrderId).ThenBy(row => row.Currency).ToList();
    }

    private sealed class Amounts(IEnumerable<FinancialFact> facts)
    {
        private readonly FinancialFact[] rows = facts.Where(f => f.Basis is "realized" or "allocated").ToArray();

        public decimal? Match(Func<string, bool> kind) => Known(rows.Where(f => kind(f.Kind)).Select(f => f.Amount));
        public decimal? Sum(string kind) => Match(value => value == kind);
        public int Quantity(string kind) => rows.Where(f => f.Kind == kind).Sum(f => f.Quantity ?? 0);
        public int KnownBasis => rows.Where(f => f.Kind == "cost-of-goods" && f.Amount.HasValue).Sum(f => f.Quantity ?? 0);
        public decimal? Contribution => Match(kind => Cost(kind) || Revenue(kind) || Fee(kind) ||
            kind is "discount" or "postage" or "refund");
    }

    private static List<FinancialCurrencyTotal> CurrencyTotals(IEnumerable<FinancialOrderTotal> source) => source
        .GroupBy(row => row.Currency).OrderBy(group => group.Key).Select(group => new FinancialCurrencyTotal(group.Key,
            Known(group.Select(r=>r.KnownMerchandise)), Known(group.Select(r=>r.KnownSellerRevenue)),
            Known(group.Select(r=>r.KnownDiscount)), Known(group.Select(r=>r.KnownFees)), Known(group.Select(r=>r.KnownPostage)),
            Known(group.Select(r=>r.KnownRefund)), Known(group.Select(r=>r.KnownCostOfGoods)), Known(group.Select(r=>r.KnownPassThrough)),
            Known(group.Select(r=>r.KnownContribution)), group.Count(r=>r.Missing.Count>0))).ToList();

    private sealed record Weight(Guid? PurchaseId, decimal Amount);

    private static async Task<List<FinancialFact>> AllocateShared(NpgsqlConnection c, NpgsqlTransaction tx,
        List<FinancialFact> facts,List<FinancialFact> commercial,long[] ids,DateTime start,DateTime end,
        SaleHistory history,CancellationToken token)
    {
        var shared = facts.Where(f => f.OrderId is not null && f.Basis == "realized" &&
            f.Amount.HasValue && (Fee(f.Kind) || f.Kind == "discount")).ToList();
        var result = facts.Where(f=>f.OrderId is not null && f.Basis=="realized" && f.Amount.HasValue &&
                f.Kind is "seller-shipping" or "seller-other" or "postage" or "refund")
            .Select(f=>f with { Basis="unallocated",Evidence="Observed order-level amount awaiting purchase attribution" }).ToList();
        result.AddRange(history.Attributed);
        // An adjustment-only period still needs the original fees and coupons,
        // with their own merchandise cutoffs. Do not recognize those fees again.
        var changed = history.Units.Where(u => u.Splits.Skip(1).Any(x => x.At >= start))
            .Select(u=>u.Line.OrderId!).ToHashSet();
        if (changed.Count>0)
        {
            shared.AddRange(commercial.Where(f => f.Kind=="discount" && f.Basis=="realized" &&
                f.Amount.HasValue && f.OccurredAt<start && changed.Contains(f.OrderId!)));
            shared.AddRange(await Settlements(c,tx,DateOnly.MinValue,DateOnly.FromDateTime(start),token,
                ids.Where(id => changed.Contains(Id(id))).ToArray()));
        }
        if (shared.Count == 0) return result;
        var movements = await Rows(c, tx, "SELECT "+CustodyColumns+" "+CustodySource+
            " WHERE m.order_id=ANY($1) AND m.shipped AND m.recorded_at<$2", CustodyRow, token, ids, end);
        var byOrder = movements.Select(row => row.Merchandise!).ToLookup(row => row.OrderId);
        var finished = history.Units.ToLookup(u=>u.Line.OrderId);
        var reconciliations = commercial.Where(f=>f.Kind=="order-line-reconciliation")
            .OrderByDescending(f=>f.OccurredAt).ThenByDescending(f=>f.OrderRevision).ToLookup(f=>f.OrderId);
        foreach (var fact in shared)
        {
            bool Available(DateTime time) => fact.AllocateBefore is { } cutoff ? time<cutoff :
                time<=(fact.MerchandiseThrough ?? fact.OccurredAt);
            var lines = byOrder[fact.OrderId].Where(line=>Available(line.OccurredAt)).ToArray();
            var units = finished[fact.OrderId].Where(u=>Available(u.Line.OccurredAt)).ToArray();
            var proof = reconciliations[fact.OrderId].FirstOrDefault(row=>Available(row.OccurredAt));
            if (fact.Currency is null || proof is null || proof.Currency!=fact.Currency || proof.Amount!=0 ||
                lines.Concat(units.Select(u=>u.Line)).Any(line=>line.OccurredAt>proof.OccurredAt ||
                    !line.Amount.HasValue || line.Currency!=fact.Currency))
            {
                if (fact.OccurredAt>=start)
                    result.Add(fact with { Basis="unallocated", Evidence="No complete same-currency merchandise reconciliation by the effective evidence cutoff" });
                continue;
            }
            var sales = units.ToDictionary(u=>u.Line.EvidenceId,u=>u.Splits[0].Sale);
            IEnumerable<(Guid? Purchase,decimal Amount)> Charges()
            {
                var weights = lines.Select(line => (Purchase:line.PurchaseId,Amount:line.Amount!.Value))
                    .Concat(sales.Values.SelectMany(Shares)).Where(row=>row.Amount>0)
                    .GroupBy(row=>row.Purchase).OrderBy(g=>g.Key)
                    .Select(g=>new Weight(g.Key,g.Sum(row=>row.Amount))).ToArray();
                var split = weights.Length==0 ? null : Allocate(fact.Amount!.Value,weights.Select(w=>w.Amount),fact.Currency);
                if (split is null) return [(null, fact.Amount!.Value)];
                return weights.Select((w,i)=>(w.PurchaseId,split[i]));
            }
            void Record(Guid? purchase,decimal amount,SplitAt? correction)
            {
                var at=correction?.At ?? fact.OccurredAt;
                if (at<start) return;
                result.Add(fact with { Basis=purchase.HasValue ? "allocated" : "unallocated",PurchaseId=purchase,
                    Amount=amount,OccurredAt=at,DateBasis=correction is null ? fact.DateBasis : "invoice-adjustment",
                    Evidence=correction is not null ? "Dated difference in shared charge after finished sale reallocation"
                        : purchase.HasValue ? $"Share of same-currency merchandise reconciled at {proof.OccurredAt:O}"
                        : "Merchandise has no linked supplier purchase or exact share",
                    ExternalReference=correction?.Cause.ToString() ?? fact.ExternalReference ?? fact.EvidenceId.ToString() });
            }
            // Only evidence known at the original fee/coupon date enters its
            // initial weights. A later change moves the difference, including
            // the null-purchase bucket, across the same fixed set of lines.
            var later = units.SelectMany(u=>u.Splits.Skip(1).Select(stamp=>(Pack:u.Line.EvidenceId,Stamp:stamp)))
                .GroupBy(x=>(x.Stamp.At,x.Stamp.Recorded,x.Stamp.Cause))
                .OrderBy(g=>g.Key.At).ThenBy(g=>g.Key.Recorded).ThenBy(g=>g.Key.Cause).ToArray();
            bool KnownThen(SplitAt stamp) => fact.AllocateBefore is { } cutoff
                ? stamp.At<cutoff && stamp.Recorded<=cutoff
                : stamp.At<=fact.OccurredAt && stamp.Recorded<=fact.OccurredAt;
            foreach(var entry in later.SelectMany(g=>g).Where(x=>KnownThen(x.Stamp))) sales[entry.Pack]=entry.Stamp.Sale;
            var prior=Charges().ToArray();
            foreach(var row in prior) Record(row.Purchase,row.Amount,null);
            foreach(var group in later.Where(g=>!KnownThen(g.First().Stamp)))
            {
                foreach(var entry in group) sales[entry.Pack]=entry.Stamp.Sale;
                var next=Charges().ToArray();
                var stamp=group.First().Stamp;
                if (stamp.At<fact.OccurredAt) stamp=stamp with {At=fact.OccurredAt};
                foreach(var row in Difference(prior,next)) Record(row.Purchase,row.Amount,stamp);
                prior=next;
            }
        }
        return result;
    }

    private static (List<FinancialLayerTotal> Purchase, List<FinancialLayerTotal> Batch) LayerTotals(
        List<FinancialFact> direct, List<FinancialFact> shared, List<FinancialOrderTotal> orders)
    {
        var orderMissing = orders.ToLookup(row => (row.OrderId,row.Currency));
        List<FinancialLayerTotal> Calculate(IEnumerable<FinancialFact> source, bool batch) => source
            .Where(row => row.PurchaseId.HasValue && row.Currency is not null && row.Basis is "realized" or "allocated" &&
                (!batch || row.DeliveryId.HasValue))
            .GroupBy(row => (Purchase:row.PurchaseId!.Value, Delivery:batch ? row.DeliveryId : null, Currency:row.Currency!))
            .Select(group =>
            {
                var amounts = new Amounts(group);
                var missing = group.Where(r=>r.OrderId is not null)
                    .SelectMany(r=>orderMissing[(r.OrderId!,r.Currency)]).SelectMany(r=>r.Missing).ToHashSet();
                if (batch && group.Any(row=>shared.Any(entry=>entry.OrderId==row.OrderId && entry.Amount!=0)))
                    missing.Add("order-level-charges");
                if (group.Any(r=>r.OrderId is not null && shared.Any(entry=>entry.OrderId==r.OrderId && entry.Basis=="unallocated")))
                    missing.Add("unallocated-shared-charges");
                return new FinancialLayerTotal(group.Key.Purchase,group.Key.Delivery,group.Key.Currency,amounts.Sum("merchandise"),
                    amounts.Sum("discount"),amounts.Match(Fee),amounts.Match(Cost),amounts.Contribution,amounts.Quantity("cost-of-goods"),
                    amounts.Quantity("cost-of-goods-return"),amounts.KnownBasis,missing.Order().ToArray());
            }).OrderBy(row=>row.PurchaseId).ThenBy(row=>row.DeliveryId).ThenBy(row=>row.Currency).ToList();
        return (Calculate(direct.Concat(shared), false),Calculate(direct,true));
    }
}
