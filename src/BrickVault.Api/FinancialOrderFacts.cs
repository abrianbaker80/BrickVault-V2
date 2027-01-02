using System.Text.Json;
using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private const string CustodyColumns = """
        m.id,m.order_id,m.order_revision,m.purchase_id,m.delivery_id,m.position_id,m.parcel_id,m.inventory_id,
        m.offer_id,m.currency,m.recorded_at,m.quantity,m.basis_slots::text,m.shipped,m.item_cost_minor,
        line->>'unitPrice',line->>'currencyCode',m.basis_mode,m.fifo_evidence,m.raw_item_cost_minor,m.item_cost_precision
        """;

    private const string CustodySource = """
        FROM brickvault.financial_order_custody m
        JOIN brickvault.sim_order_revisions r ON r.order_id=m.order_id AND r.revision=m.order_revision
        LEFT JOIN LATERAL (SELECT line FROM jsonb_array_elements(r.evidence->'lines') line
            WHERE line->>'inventoryId'=m.inventory_id::text) matched ON m.shipped
        """;

    private sealed record CustodyAmounts(FinancialFact Basis, FinancialFact? Merchandise);

    private static CustodyAmounts CustodyRow(NpgsqlDataReader r)
    {
        var shipped = r.GetBoolean(13);
        var currency = r.GetString(9);
        var quantity = r.GetInt32(11);
        var fact = new FinancialFact(shipped ? "cost-of-goods" : "cost-of-goods-return", "realized",
            r.GetDateTime(10), shipped ? "carrier-handoff" : "physical-return", currency,
            (shipped ? -1 : 1) * Receipt(Optional<decimal>(r,14), currency),
            r.GetGuid(0), String(r,17) switch
            {
                "opening" => "Declared opening unit cost and original pack slots",
                "fifo" => "Mixed-bin FIFO receipt assignment · "+String(r,18),
                _ => "Identified receipt layer and assigned original slots"
            },
            OrderId: Id(r.GetInt64(1)),
            OrderRevision: r.GetInt32(2), PurchaseId: Optional<Guid>(r,3), DeliveryId: Optional<Guid>(r,4),
            PositionId: r.GetGuid(5), ParcelId: r.GetGuid(6), InventoryId: Id(r.GetInt64(7)), OfferId: Optional<Guid>(r,8),
            Quantity: quantity, Slots: r.GetString(12), RecordedMinor: Optional<decimal>(r,19), AmountPrecision: r.GetString(20));
        var price = Parse(String(r,15));
        var sellingCurrency = String(r,16);
        return new(fact, !shipped ? null : fact with
        {
            Kind = "merchandise",
            Currency = sellingCurrency,
            Amount = sellingCurrency is not null ? Extended(price,quantity) : null,
            Evidence = "Accepted order line at carrier handoff × handed quantity",
            RecordedMinor = null,
            AmountPrecision = null,
        });
    }

    private static async Task<List<FinancialFact>> OrderFacts(NpgsqlConnection c, NpgsqlTransaction tx, DateTime start,
        DateTime end, CancellationToken token)
    {
        var movements = await Rows(c, tx, "SELECT "+CustodyColumns+" "+CustodySource+
            " WHERE m.recorded_at >= $1 AND m.recorded_at < $2", CustodyRow, token, start, end);
        var facts = new List<FinancialFact>();
        foreach (var movement in movements)
        {
            facts.Add(movement.Basis);
            if (movement.Merchandise is { } line) facts.Add(line);
        }
        facts.AddRange(await Rows(c, tx, """
            SELECT a.id,a.allocation_id,a.order_id,a.order_revision,a.purchase_id,a.delivery_id,a.position_id,
                a.parcel_id,a.inventory_id,a.offer_id,a.currency,a.recorded_at,a.basis_slots::text,a.amount_minor,
                a.recorded_at=m.recorded_at,i.component_kind
            FROM brickvault.financial_custody_adjustments a
            JOIN brickvault.financial_invoice_components i ON i.id=a.component_id
            JOIN brickvault.financial_custody m ON m.id=a.id
            WHERE a.recorded_at >= $1 AND a.recorded_at < $2
            """, r => new FinancialFact("landed-cost-adjustment", "realized", r.GetDateTime(11),
                r.GetBoolean(14) ? "custody-event" : "invoice-adjustment", r.GetString(10),
                Receipt(Optional<long>(r,13), r.GetString(10)), r.GetGuid(1),
                "Supplier "+r.GetString(15)+" applied to original receipt slots", r.GetGuid(0).ToString(),
                Id(r.GetInt64(2)), r.GetInt32(3), r.GetGuid(4), r.GetGuid(5), r.GetGuid(6),
                r.GetGuid(7), Id(r.GetInt64(8)), r.GetGuid(9), Slots: r.GetString(12)), token, start, end));
        facts.AddRange(await Rows(c, tx, """
            SELECT e.id,e.order_id,e.order_revision,e.recorded_at,e.parcel_id,p.id,p.currency,p.actual_cost
            FROM brickvault.financial_order_handoffs e
            LEFT JOIN brickvault.fulfillment_shipping_documents d ON d.id=e.document_id
            LEFT JOIN brickvault.fulfillment_postage p ON p.id=d.postage_id
            WHERE e.recorded_at >= $1 AND e.recorded_at < $2
            """, r => new FinancialFact("postage", "realized", r.GetDateTime(3), "carrier-handoff", String(r,6),
                -Optional<decimal>(r,7), Optional<Guid>(r,5) ?? r.GetGuid(0), "Carrier purchase attached to handed parcel",
                OrderId: Id(r.GetInt64(1)), OrderRevision: r.GetInt32(2), ParcelId: r.GetGuid(4)), token, start, end));
        facts.AddRange(await Rows(c, tx, """
            SELECT id,order_id,revision,recorded_at,currency,amount,external_reference,evidence,status
            FROM brickvault.fulfillment_refund_reviews
            WHERE recorded_at >= $1 AND recorded_at < $2 AND status IN ('observed','no-refund')
            """, r => new FinancialFact("refund", r.GetString(8) == "observed" ? "realized" : "coverage",
                r.GetDateTime(3), "refund-observed", String(r,4), -Optional<decimal>(r,5), r.GetGuid(0),
                r.GetString(7), String(r,6), Id(r.GetInt64(1)), r.GetInt32(2)), token, start, end));
        facts.AddRange(await Settlements(c,tx,DateOnly.FromDateTime(start),DateOnly.FromDateTime(end),token));
        return facts;
    }

    private static Task<List<FinancialFact>> Settlements(NpgsqlConnection c,NpgsqlTransaction tx,DateOnly start,
        DateOnly end,CancellationToken token,long[]? pastFees=null) => Rows(c,tx,"""
            SELECT id,order_id,revision,effective_date,currency,amount,external_reference,evidence,kind,recorded_at
            FROM brickvault.financial_settlement_entries WHERE effective_date >= $1 AND effective_date < $2
                AND ($3::bigint[] IS NULL OR (order_id=ANY($3) AND kind IN ('marketplace-fee','payment-fee','other-expense')))
            """, r => new FinancialFact(r.GetString(8), r.GetString(8) == "pass-through" ? "pass-through" : "realized",
                Utc(r.GetFieldValue<DateOnly>(3)), "settlement-effective", r.GetString(4),
                r.GetDecimal(5) * (Fee(r.GetString(8)) ? -1 : 1), r.GetGuid(0), r.GetString(7),
                r.GetString(6), Id(r.GetInt64(1)), r.GetInt32(2))
                { KnownAt=r.GetDateTime(9),AllocateBefore=SettlementAllocationCutoff(r.GetFieldValue<DateOnly>(3),r.GetDateTime(9)) }, token,
                start,end,Nullable(NpgsqlTypes.NpgsqlDbType.Array | NpgsqlTypes.NpgsqlDbType.Bigint,pastFees));

    // Date-only statement evidence can use earlier same-day sales already
    // witnessed when it was saved, never a subsequent amended handoff.
    internal static DateTime SettlementAllocationCutoff(DateOnly effectiveDate,DateTime recorded)
    {
        var close=Utc(effectiveDate.AddDays(1));
        return recorded<close ? recorded : close;
    }

    private sealed record Statement(Guid Id, DateTimeOffset RecordedAt, decimal Amount);
    private sealed record Commercial(Guid Id, long Order, int Revision, DateTime At, OrderCost Cost,
        decimal? PastLines, bool LineCoverage,IReadOnlyList<Statement> Statements);
    private sealed record Coupon(FinancialFact Handoff,decimal Amount,DateTime At,Guid? ConfirmationId);

    private static async Task<List<FinancialFact>> OrderTerms(NpgsqlConnection c, NpgsqlTransaction tx,
        DateTime end,CancellationToken token,long[] orderIds)
    {
        var events = await Rows(c, tx, """
            SELECT e.id,e.order_id,e.order_revision,e.recorded_at,r.evidence->'cost',comparison.revenue::text,comparison.prices_known,
                settlement.observations
            FROM brickvault.financial_order_handoffs e
            JOIN brickvault.sim_order_revisions r ON r.order_id=e.order_id AND r.revision=e.order_revision
            CROSS JOIN LATERAL (
                WITH lines AS (
                    SELECT (line->>'inventoryId')::bigint inventory_id,(line->>'quantity')::int needed
                    FROM jsonb_array_elements(r.evidence->'lines') line
                ), moves AS (
                    SELECT m.inventory_id,m.quantity,observed.line
                    FROM brickvault.financial_order_custody m
                    JOIN brickvault.sim_order_revisions used ON used.order_id=m.order_id AND used.revision=m.order_revision
                    LEFT JOIN LATERAL(SELECT line FROM jsonb_array_elements(used.evidence->'lines') line
                        WHERE line->>'inventoryId'=m.inventory_id::text) observed ON true
                    WHERE m.order_id=e.order_id AND m.shipped AND m.custody_revision<=e.revision
                    UNION ALL
                    SELECT s.inventory_id,1,observed.line
                    FROM brickvault.finished_shipments s
                    JOIN brickvault.fulfillment_events h ON h.id=s.handoff_id
                    JOIN brickvault.sim_order_revisions used ON used.order_id=h.order_id AND used.revision=h.order_revision
                    LEFT JOIN LATERAL(SELECT line FROM jsonb_array_elements(used.evidence->'lines') line
                        WHERE line->>'inventoryId'=s.inventory_id::text) observed ON true
                    WHERE h.order_id=e.order_id AND h.revision<=e.revision
                ), amounts AS (
                    SELECT inventory_id,sum(quantity) sent,sum(quantity*(line->>'unitPrice')::numeric) revenue,
                        bool_and(coalesce((line->>'unitPrice')::numeric>=0 AND line->>'currencyCode'=r.evidence->'cost'->>'currencyCode',false)) known
                    FROM moves GROUP BY inventory_id
                )
                SELECT bool_and(coalesce(needed=sent,false)) complete,sum(revenue) revenue,
                    coalesce(bool_and(known),false) prices_known
                FROM lines FULL JOIN amounts USING(inventory_id)
            ) comparison
            CROSS JOIN LATERAL (
                SELECT coalesce(jsonb_agg(jsonb_build_object('id',s.id,'recordedAt',s.recorded_at,'amount',s.amount)
                    ORDER BY s.recorded_at,s.id),'[]'::jsonb) observations
                FROM brickvault.financial_settlement_entries s
                JOIN brickvault.sim_order_revisions witnessed ON witnessed.order_id=s.order_id AND witnessed.revision=s.revision
                WHERE s.order_id=e.order_id AND s.kind='pass-through' AND s.currency=r.evidence->'cost'->>'currencyCode'
                    AND s.currency=witnessed.evidence->'cost'->>'currencyCode'
                    AND s.effective_date<($1 AT TIME ZONE 'UTC')::date AND s.recorded_at<$1
                    AND NOT EXISTS(
                        SELECT FROM unnest(ARRAY['subtotal','grandTotal','shipping','insurance','etc1','etc2','credit','coupon']) terms(key)
                        WHERE (witnessed.evidence->'cost'->>terms.key)::numeric
                            IS DISTINCT FROM (r.evidence->'cost'->>terms.key)::numeric)
            ) settlement
            WHERE e.recorded_at<$1 AND e.order_id=ANY($2) AND comparison.complete
            ORDER BY e.order_id,e.revision
            """, r => new Commercial(r.GetGuid(0), r.GetInt64(1), r.GetInt32(2), r.GetDateTime(3),
                JsonSerializer.Deserialize<OrderCost>(r.GetString(4),Json)!, Parse(String(r,5)), r.GetBoolean(6),
                JsonSerializer.Deserialize<Statement[]>(r.GetString(7),Json)!),
                token,end,orderIds);
        var facts = new List<FinancialFact>();
        var recognized = new Dictionary<(long Order,string Kind),(string? Currency,decimal Amount)>();
        var coupons = new List<Coupon>();
        foreach (var row in events)
        {
            var cost = row.Cost;
            var subtotal = Parse(cost.Subtotal);
            var coversLines = row.LineCoverage && subtotal.HasValue && subtotal == row.PastLines;
            var context = new FinancialFact("order-subtotal", "observed", row.At, "complete-handoff", cost.CurrencyCode, subtotal,
                row.Id, "Accepted order header at complete handoff", OrderId: Id(row.Order), OrderRevision: row.Revision);
            facts.Add(context);
            void Add(string kind, decimal? amount, string basis = "observed", string? evidence = null) =>
                facts.Add(context with { Kind = kind, Amount = amount, Basis = basis, Evidence = evidence ?? context.Evidence });
            void Recognize(string kind, decimal? amount, bool supported, string evidence)
            {
                if (amount is not { } current || !supported || cost.CurrencyCode is null)
                {
                    Add(kind,amount,"observed",evidence);
                    return;
                }
                if (recognized.TryGetValue((row.Order,kind),out var earlier))
                {
                    if (earlier.Currency != cost.CurrencyCode) { Add(kind,amount,"observed","Order currency changed at a later handoff"); return; }
                    if (earlier.Amount != current)
                        Add(kind,current-earlier.Amount,"realized","Difference from the already recognized complete-handoff terms");
                }
                else Add(kind,current,"realized",evidence);
                recognized[(row.Order,kind)] = (cost.CurrencyCode,current);
            }
            Add("order-grand-total", Parse(cost.GrandTotal));
            var shipping = Parse(cost.Shipping);
            Recognize("seller-shipping",shipping,true,"Seller shipping in the accepted order header");
            var coupon = Parse(cost.Coupon);
            var credit = Parse(cost.Credit);
            var insurance = Parse(cost.Insurance);
            var other1 = Parse(cost.Etc1);
            var other2 = Parse(cost.Etc2);
            var gross = Parse(cost.GrandTotal);
            var rest = subtotal + (shipping ?? 0) + (insurance ?? 0) + (other1 ?? 0) + (other2 ?? 0);
            var couponMagnitude = coupon.HasValue ? Math.Abs(coupon.Value) : (decimal?)null;
            var creditMagnitude = credit.HasValue ? Math.Abs(credit.Value) : (decimal?)null;
            var grossDifference = gross - (rest - (couponMagnitude ?? 0) - (creditMagnitude ?? 0));
            var coveredByPassThrough = grossDifference is >0 && grossDifference==row.Statements.Sum(s=>s.Amount);
            var reconcilesAtHandoff = coversLines && (grossDifference==0 || grossDifference is >0 &&
                grossDifference==row.Statements.Where(s=>s.RecordedAt.UtcDateTime<=row.At).Sum(s=>s.Amount));
            var discount = context with { Kind="discount",Amount=-couponMagnitude,
                Evidence="Observed coupon reconciles to line subtotal and order gross" };
            if (couponMagnitude is decimal known && cost.CurrencyCode is not null && (reconcilesAtHandoff || known==0))
                coupons.Add(new(discount,-known,row.At,null));
            else
            {
                Add("discount",coupon,"observed","Observed coupon; amount included in subtotal or order gross is unresolved");
                if (couponMagnitude is >0 && cost.CurrencyCode is not null && coversLines && grossDifference is >0 &&
                    ConfirmedStatement(row.Statements,row.At,grossDifference.Value) is { } confirmed)
                    coupons.Add(new(discount,-couponMagnitude.Value,confirmed.RecordedAt.UtcDateTime,confirmed.Id));
            }
            Add("order-gross-reconciliation",coveredByPassThrough ? 0 : grossDifference,"coverage", coveredByPassThrough
                ? "Observed order gross reconciles with documented marketplace-collected pass-through"
                : grossDifference==0 ? "Observed order gross agrees with its documented components"
                : "Observed order gross and documented components leave an unexplained difference");
            Add("order-credit", credit, "observed", "Observed order credit; settlement treatment needs evidence");
            Add("order-insurance", insurance);
            Add("order-other-1", other1);
            Add("order-other-2", other2);
            Add("order-line-reconciliation", coversLines ? 0 : null, "coverage",
                coversLines ? "Accepted subtotal agrees with all handed line revenue" : "Subtotal and handed line revenue do not reconcile");
        }
        facts.AddRange(CouponFacts(coupons));
        return facts;
    }

    private static Statement? ConfirmedStatement(IReadOnlyList<Statement> statements,DateTime handoff,decimal gap)
    {
        decimal total=0;
        foreach (var statement in statements)
        {
            total+=statement.Amount;
            if (total>gap) return null;
            if (statement.RecordedAt.UtcDateTime>handoff && statement.Amount>0 && total==gap) return statement;
        }
        return null;
    }

    private static List<FinancialFact> CouponFacts(List<Coupon> coupons)
    {
        var facts = new List<FinancialFact>();
        foreach (var order in coupons.GroupBy(coupon=>coupon.Handoff.OrderId))
        {
            var recognized = new SortedDictionary<int,Coupon>();
            foreach (var item in order.Select((coupon,index)=>(Coupon:coupon,Index:index))
                .OrderBy(item=>item.Coupon.At).ThenBy(item=>item.Index))
            {
                var coupon=item.Coupon;
                var previous=recognized.LastOrDefault(known=>known.Key<item.Index).Value;
                var successor=recognized.FirstOrDefault(known=>known.Key>item.Index).Value;
                if (recognized.Count>0 && recognized.First().Value.Handoff.Currency!=coupon.Handoff.Currency)
                {
                    facts.Add(coupon.Handoff with { Evidence="Order currency changed at a later handoff" });
                    continue;
                }
                var difference=coupon.Amount-(previous?.Amount ?? 0);
                void Post(Coupon origin,decimal amount,string evidence)
                {
                    facts.Add(origin.Handoff with { Basis="realized",OccurredAt=coupon.At,
                        DateBasis=coupon.ConfirmationId.HasValue ? "settlement-confirmed" : "complete-handoff",
                        Amount=amount,Evidence=evidence,ExternalReference=coupon.ConfirmationId?.ToString(),
                        MerchandiseThrough=origin.Handoff.OccurredAt });
                }
                if (difference!=0 || recognized.Count==0)
                    Post(coupon,difference,coupon.ConfirmationId.HasValue
                        ? "Marketplace-collected pass-through confirms the coupon for this complete handoff"
                        : coupon.Handoff.Evidence);
                // A newer coupon may already include the old amount. Recognize
                // the late evidence on its own date and correct the successor's
                // purchase attribution without changing the order's latest total.
                if (successor is not null && difference!=0)
                    Post(successor,-difference,"Successor coupon share corrected after confirmation of earlier terms");
                if (coupon.ConfirmationId.HasValue)
                    facts.Add(coupon.Handoff with { Kind="discount-confirmed",Basis="coverage",OccurredAt=coupon.At,
                        DateBasis="settlement-confirmed",ExternalReference=coupon.ConfirmationId.Value.ToString(),
                        Evidence="Matching marketplace-collected pass-through confirms the accepted coupon" });
                recognized[item.Index]=coupon;
            }
        }
        return facts;
    }

    private static bool Fee(string kind) => kind is "marketplace-fee" or "payment-fee" or "other-expense";
}
