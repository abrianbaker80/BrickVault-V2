using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ResalePreviewSplitsByPurchaseCostAndReflectsLaterFreightWithoutPosting()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var frame = await fixture.Catalog("Fictional resale frame");
        var roof = await fixture.Catalog("Fictional resale roof");
        var (_, frames) = await ReceiveCostLayer(db, frame, "USD", 1500m, 1, 1);
        var (_, roofs) = await ReceiveCostLayer(db, roof, "USD", 500m, 1);
        var roofBin = Assert.Single(roofs);
        var plan = Plan(Line(frame, 2), Line(roof, 1)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(plan.Id, project.Revision);
        var left = await fixture.Save(Hold(frames[0], plan.Name, 1, frames[1].Placement.Revision, link));
        var right = await fixture.Save(Hold(frames[1], plan.Name, 1, left.Revision, link));
        Task<ProjectMaterialCosts> Quote() => projects.MaterialCosts(plan.Id, project.Revision, token, saleMinor: 10000, saleCurrency: "USD");

        // The roof is available in stock, but the project has not secured it.
        AssertUnallocatedResale(await Quote());
        var roofHold = await fixture.Save(Hold(roofBin, plan.Name, 1, roofBin.Placement.Revision, link));
        Assert.Null((await projects.MaterialCosts(plan.Id, project.Revision, token)).Resale);

        async Task CheckShares(string roofMaterial, int frameShare, int roofShare)
        {
            var result = await Quote();
            var sale = result.Resale;
            Assert.NotNull(sale);
            Assert.Equal(("USD", 10000, 0, "allocated"), (sale.Currency, sale.SaleMinor, sale.UnallocatedMinor, sale.Reason));
            Assert.Equal(new[] { frames[0].PurchaseId, roofBin.PurchaseId }.Order(), sale.Purchases.Select(p => p.PurchaseId).Order());
            var frameRow = Assert.Single(sale.Purchases, p => p.PurchaseId == frames[0].PurchaseId);
            var roofRow = Assert.Single(sale.Purchases, p => p.PurchaseId == roofBin.PurchaseId);
            var holds = result.Receipts.SelectMany(receipt => receipt.Holds).ToArray();
            var frameReference = Assert.Single(holds.Where(h => h.PurchaseId == frames[0].PurchaseId).Select(h => h.PurchaseReference).Distinct());
            var roofReference = Assert.Single(holds, h => h.HoldId == roofHold.EntityId).PurchaseReference;
            Assert.Equal((frameReference, "1500", frameShare), (frameRow.PurchaseReference, frameRow.MaterialMinor, frameRow.ShareMinor));
            Assert.Equal((roofReference, roofMaterial, roofShare), (roofRow.PurchaseReference, roofRow.MaterialMinor, roofRow.ShareMinor));
            Assert.Equal(sale.SaleMinor, sale.Purchases.Sum(p => p.ShareMinor));
        }

        await CheckShares("500", 7500, 2500);
        await CheckShares("500", 7500, 2500);
        var small = (await projects.MaterialCosts(plan.Id, project.Revision, token, saleMinor: 1, saleCurrency: "USD")).Resale;
        Assert.NotNull(small);
        Assert.Equal(0, small.UnallocatedMinor);
        Assert.Equal(new[] { 0, 1 }, small.Purchases.Select(row => row.ShareMinor).Order());

        var receiving = new Receiving(db);
        var freightCommand = new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = roofBin.PurchaseId, ExpectedRevision = roofHold.Revision,
            Currency = "USD", ComponentKind = "freight", AmountMinor = 1000, Source = "Fictional roof freight invoice"
        };
        var freight = await receiving.Save(freightCommand, Guid.NewGuid(), token);
        await CheckShares("1500", 5000, 5000);
        var frameStock = await fixture.PositionHolds(frames[1]);
        var roofStock = await fixture.PositionHolds(roofBin);
        Assert.Equal((right.Revision, 1, 1), (frameStock.PurchaseRevision, frameStock.LedgerQuantity, frameStock.ReservedQuantity));
        Assert.Equal((freight.Revision, 1, 1), (roofStock.PurchaseRevision, roofStock.LedgerQuantity, roofStock.ReservedQuantity));

        await receiving.Save(freightCommand with
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = freight.Revision, ComponentKind = "fee", AmountMinor = null,
            Source = "Fictional fee awaiting supplier confirmation"
        }, Guid.NewGuid(), token);
        AssertUnallocatedResale(await Quote());
    }

    [Theory]
    [InlineData(1500, null, "USD")]
    [InlineData(0, 0, "USD")]
    [InlineData(1500, 500, "JPY")]
    [Trait("Requires", "PostgreSQL")]
    public async Task ResalePreviewKeepsAllProceedsUnallocatedForUnknownZeroTotalOrMixedMaterialCosts(
        int firstMinor, int? secondMinor, string secondCurrency)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional resale window");
        var (_, first) = await ReceiveCostLayer(db, item, "USD", firstMinor, 1);
        var (_, second) = await ReceiveCostLayer(db, item, secondCurrency, secondMinor, 1);
        var plan = Plan(Line(item, 2)) with { Workflow = new("planned", "resale") };
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(plan.Id, project.Revision);
        foreach (var bin in first.Concat(second))
            await fixture.Save(Hold(bin, plan.Name, 1, bin.Placement.Revision, link));
        var result = await new BuildProjects(db).MaterialCosts(plan.Id, project.Revision, token, saleMinor: 10000, saleCurrency: "USD");
        Assert.All(result.Receipts, row => Assert.Equal(1, row.Quantity));
        AssertUnallocatedResale(result);
    }

    [Theory]
    [InlineData(null, false)]
    [InlineData("personal", false)]
    [InlineData("resale", true)]
    [Trait("Requires", "PostgreSQL")]
    public async Task SaleEstimatesRequireAnActiveProjectWithExplicitResaleUse(string? use, bool archive)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var item = await fixture.Catalog("Fictional project without active resale use");
        var plan = Plan(Line(item, 1)) with { Workflow = use is null ? null : new("planned", use) };
        var project = await fixture.Save(plan);
        if (archive)
            project = await fixture.Save(Edit(plan, project.Revision) with { Archived = true });

        var projects = new BuildProjects(db);
        var token = TestContext.Current.CancellationToken;
        await Assert.ThrowsAsync<Fault>(() => projects.MaterialCosts(plan.Id, project.Revision, token, saleMinor: 10000, saleCurrency: "USD"));
        Assert.Equal(project.Revision, (await fixture.ReadProject(plan.Id)).Revision);
    }

    private static void AssertUnallocatedResale(ProjectMaterialCosts preview)
    {
        var sale = preview.Resale;
        Assert.NotNull(sale);
        Assert.Equal(("USD", 10000, 10000), (sale.Currency, sale.SaleMinor, sale.UnallocatedMinor));
        Assert.False(string.IsNullOrWhiteSpace(sale.Reason));
        Assert.NotEqual("allocated", sale.Reason);
        Assert.All(sale.Purchases, purchase => Assert.Equal(0, purchase.ShareMinor));
    }
}
