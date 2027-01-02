using Xunit;

namespace BrickVault.Api.Tests;

public sealed class BuildRevenueTests
{
    private static readonly Guid First = Guid.Parse("00000001-0000-0000-0000-000000000001");
    private static readonly Guid Second = Guid.Parse("00000002-0000-0000-0000-000000000002");
    private static readonly Guid Third = Guid.Parse("00000003-0000-0000-0000-000000000003");

    [Fact]
    public void EarlierEffectiveInvoicePreservesTheOriginalPostingAndCorrectsItsSuccessor()
    {
        var start=new DateTime(2026,1,1,0,0,0,DateTimeKind.Utc);
        var later=new FinancialReports.Change<(decimal A,decimal B)>(start.AddDays(2),start.AddDays(2),Second,(0,1));
        var backdated=new FinancialReports.Change<(decimal A,decimal B)>(start.AddDays(1),start.AddDays(4),First,(1,0));
        FinancialReports.Distribution Project(IEnumerable<(decimal A,decimal B)> changes)
        {
            var rows=changes.ToArray();
            var amount=FinancialMoney.Allocate(19.50m,[2+rows.Sum(r=>r.A),1+rows.Sum(r=>r.B)],"USD")!;
            return new("allocated",[(First,amount[0]),(Second,amount[1])]);
        }
        var entries=FinancialReports.Schedule(start,Third,new[]{backdated,later},Project);
        Assert.Equal(4,entries.Count);
        Assert.Equal(Second,entries[1].Cause);
        Assert.Equal(-3.25m,entries[1].Value.Amounts.Single(x=>x.Purchase==First).Amount);
        Assert.Equal(First,entries[2].Cause);
        Assert.Equal(start.AddDays(1),entries[2].At);
        Assert.Equal(start.AddDays(2),entries[3].At);
        Assert.Equal(start.AddDays(4),entries[3].Recorded);
        decimal ShareThrough(int day) => entries.Where(e=>e.At<=start.AddDays(day))
            .SelectMany(e=>e.Value.Amounts).Where(x=>x.Purchase==First).Sum(x=>x.Amount);
        Assert.Equal(13m,ShareThrough(0));
        Assert.Equal(14.62m,ShareThrough(1));
        Assert.Equal(11.70m,ShareThrough(2));
        Assert.Equal(19.50m,entries.SelectMany(e=>e.Value.Amounts).Sum(x=>x.Amount));
    }

    [Theory]
    [InlineData(-2, 0)]
    [InlineData(0, 0)]
    [InlineData(1, 1)]
    [InlineData(2, 2)]
    public void LandedCostEffectiveThroughPhysicalReturnReversesAtReceipt(int effectiveDay, int soldDay)
    {
        var handoff = new DateTime(2026, 1, 1, 13, 0, 0, DateTimeKind.Utc);
        var received = handoff.AddDays(2);
        Assert.Equal(new[] { (handoff.AddDays(soldDay), -1), (received, 1) },
            FinancialReports.FinishedLandedCostMoments(handoff, received, handoff.AddDays(effectiveDay)).ToArray());
    }

    [Fact]
    public void ChargesEffectiveAfterReturnStayOffSoldCost()
    {
        var handoff = new DateTime(2026, 1, 1, 13, 0, 0, DateTimeKind.Utc);
        var received = handoff.AddDays(2);
        var effective = received.AddTicks(1);
        Assert.Empty(FinancialReports.FinishedLandedCostMoments(handoff, received, effective));
        Assert.Equal((effective, -1), Assert.Single(FinancialReports.FinishedLandedCostMoments(handoff, null, effective)));
    }

    [Fact]
    public void CorrectionsIncludeUnallocatedMerchandiseAndPreserveExactSalePrecision()
    {
        (Guid? Purchase, decimal Amount)[] split = [(First,13.0001m),(Second,6.5m)];
        (Guid? Purchase, decimal Amount)[] unresolved = [(null,19.5001m)];
        var reverse = FinancialReports.Difference(split,unresolved).ToArray();
        Assert.Equal(3,reverse.Length);
        Assert.Equal(0m,reverse.Sum(row=>row.Amount));
        Assert.Contains(reverse, row=>row.Purchase==First && row.Amount==-13.0001m);
        Assert.Contains(reverse, row=>row.Purchase==null && row.Amount==19.5001m);
        Assert.Equal(reverse.Select(row=>(row.Purchase,-row.Amount)),FinancialReports.Difference(unresolved,split));
        Assert.Empty(FinancialReports.Difference(split,split.Reverse()));
        Assert.Throws<InvalidOperationException>(() => FinancialReports.Difference(split,[(First,19.50m)]).ToArray());
    }

    [Fact]
    public void DatedFeeCorrectionsLeaveAnUnrelatedPurchasesShareAlone()
    {
        var delta=FinancialReports.Difference([(First,-2m),(Second,-1m),(Third,-3m)],
            [(First,-1.5m),(Second,-1.5m),(Third,-3m)]).ToArray();
        Assert.Equal(2,delta.Length);
        Assert.Contains(delta,row=>row.Purchase==First && row.Amount==0.5m);
        Assert.Contains(delta,row=>row.Purchase==Second && row.Amount==-0.5m);
    }

    [Theory]
    [InlineData("USD")]
    [InlineData("JPY")]
    [InlineData("KWD")]
    public void GroupOriginalPurchasesBeforeAssigningIndivisibleSaleUnits(string currency)
    {
        var mixed = Guid.NewGuid();
        var single = Guid.NewGuid();
        ProjectMaterialReceipt[] receipts =
        [
            new(mixed, currency, 1, 0, "0.3", "0", true, []),
            new(single, currency, 1, 0, "0.2", "0", true, [])
        ];
        MaterialContribution[] sources =
        [
            new(mixed, Second, "Donor", currency, 0.2m, 0, true),
            new(mixed, First, "Original", currency, 0.1m, 0, true),
            new(single, First, "Original", currency, 0.2m, 0, true)
        ];
        var result = BuildRevenue.Split(101, currency, receipts, sources, true);
        Assert.Equal("allocated", result.Reason);
        Assert.Equal(0, result.UnallocatedMinor);
        Assert.Equal(new ProjectPurchaseShare(First, "Original", "0.3", 60), result.Purchases[0]);
        Assert.Equal(new ProjectPurchaseShare(Second, "Donor", "0.2", 41), result.Purchases[1]);
        Assert.Equal(2, result.Purchases.Count);
        var reversed = BuildRevenue.Split(101, currency, receipts.Reverse().ToArray(), sources.Reverse().ToArray(), true);
        Assert.Equal(result.Purchases.ToArray(), reversed.Purchases.ToArray());
    }

    [Fact]
    public void OneAcceptedUnitUsesExactAdjustedWeightsAndKeepsSubCentSaleUnits()
    {
        var delivery = Guid.NewGuid();
        ProjectMaterialReceipt[] receipts = [new(delivery, "USD", 3, 0, "2.3", "-2", true, [])];
        MaterialContribution[] sources =
        [
            new(delivery, Second, "Donor", "USD", 0.2m, 0, true),
            new(delivery, First, "Original", "USD", 2.1m, -2, true)
        ];
        var sale = BuildRevenue.SplitMerchandise(19.501m, "USD", receipts, sources, false);
        Assert.Equal("allocated", sale.Reason);
        Assert.Equal(0, sale.Unallocated);
        Assert.Equal(new BuildRevenue.PurchaseAmount(First, "Original", 0.1m, 6.5m), sale.Purchases[0]);
        Assert.Equal(new BuildRevenue.PurchaseAmount(Second, "Donor", 0.2m, 13.001m), sale.Purchases[1]);
        Assert.Equal(sale.Merchandise, sale.Purchases.Sum(row => row.Share));
        var reversed = BuildRevenue.SplitMerchandise(19.501m, "USD", receipts, sources.Reverse().ToArray(), false);
        Assert.Equal(sale.Purchases.ToArray(), reversed.Purchases.ToArray());
        var free = BuildRevenue.SplitMerchandise(0, "USD", receipts, sources, false);
        Assert.Equal(2, free.Purchases.Count);
        Assert.All(free.Purchases, row => Assert.Equal(0, row.Share));
        Assert.Throws<ArgumentOutOfRangeException>(() =>
            BuildRevenue.SplitMerchandise(-1, "USD", receipts, sources, false));
    }

    [Fact]
    public void IncompleteEvidenceDoesNotAssignTheWholePriceToTheKnownPurchase()
    {
        var delivery = Guid.NewGuid();
        var receipt = new ProjectMaterialReceipt(delivery, "USD", 1, 0, "1", "0", true, []);
        MaterialContribution[] sources = [new(delivery, First, "Known", "USD", 1m, 0, true)];
        void Reject(string reason, ProjectMaterialReceipt input, bool opening = false)
        {
            var sale = BuildRevenue.SplitMerchandise(19.5001m, "USD", [input], sources, opening);
            Assert.Equal(reason, sale.Reason);
            Assert.Empty(sale.Purchases);
            Assert.Equal(19.5001m, sale.Unallocated);
        }
        Reject("unverified-source", receipt, true);
        Reject("different-currencies", receipt with { Currency = "EUR" });
        Reject("unknown-cost", receipt with { ItemCostMinor = null });
        Reject("incomplete-charges", receipt with { AdjustmentsComplete = false });
        Reject("unverified-source", receipt with { ItemCostMinor = "2" });
    }

    [Fact]
    public void AVerifiedFreeComponentReceivesZeroWhileDiscountsChangeTheOtherWeights()
    {
        var delivery = Guid.NewGuid();
        ProjectMaterialReceipt[] receipts = [new(delivery, "USD", 1, 0, "40", "-10", true, [])];
        MaterialContribution[] sources =
        [
            new(delivery, First, "Free", "USD", 0, 0, true),
            new(delivery, Second, "Discounted", "USD", 20, -10, true),
            new(delivery, Third, "Paid", "USD", 20, 0, true)
        ];
        var sale = BuildRevenue.Split(100, "USD", receipts, sources, true);
        Assert.Equal(new[] { 0, 33, 67 }, sale.Purchases.Select(row => row.ShareMinor));
        Assert.Equal(100, sale.Purchases.Sum(row => row.ShareMinor));
        Assert.Equal(0, sale.UnallocatedMinor);
    }

    [Fact]
    public void DisputedAndUnreconciledEntriesCannotRedirectRevenueToTheRemainingPurchases()
    {
        var delivery = Guid.NewGuid();
        var receipt = new ProjectMaterialReceipt(delivery, "USD", 1, 0, "20", "0", true, []);
        var source = new MaterialContribution(delivery, First, "Known", "USD", 20, 0, true);
        void Reject(string reason, ProjectMaterialReceipt input, params MaterialContribution[] sources)
        {
            var result = BuildRevenue.Split(101, "USD", [input], sources, true);
            Assert.Equal(reason, result.Reason);
            Assert.Empty(result.Purchases);
            Assert.Equal(101, result.UnallocatedMinor);
        }
        Reject("unverified-source", receipt, source with { SourceVerified = false });
        Reject("unverified-source", receipt, source with { ItemMinor = 19 });
        Reject("unverified-source", receipt, source with { AdjustmentMinor = 1 });
        Reject("unverified-source", receipt, source with { Currency = "EUR" });
        Reject("review-holds", receipt with { ReviewQuantity = 1 }, source);
        Reject("negative-cost", receipt with { AdjustmentMinor = "-1" }, source,
            new MaterialContribution(delivery, Second, "Credit", "USD", 0, -1, true));
    }
}
