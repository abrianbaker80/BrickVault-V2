using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedDraftUsesOnlyConsumedSlotsAndReflectsLateFreightAndDiscount()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var (build, frame, roof) = await AssembleForDraftEstimate(fixture, db, 1000, "USD", token);
        var projects = new BuildProjects(db);
        var drafts = new FinishedDrafts(db);
        var draft = PrepareDraft(build) with { UnitPriceMinor = 10000 };
        var receipt = await drafts.Save(draft, Guid.NewGuid(), token);

        Task<FinishedDraftEstimate> Estimate() => projects.DraftEstimate(draft.PositionId, draft.OfferId, token);
        Task<ProjectUseEvidence> Evidence() => projects.UseEvidence(build.Posting.ProjectId, draft.PositionId, token);
        var original = await Evidence();
        var roofInput = Assert.Single(build.Posting.Inputs, row => row.PurchaseId == roof.PurchaseId);
        var frameInput = Assert.Single(build.Posting.Inputs, row => row.PurchaseId == frame.PurchaseId);
        var roofMaterial = Assert.Single(original.Materials, row => row.HoldId == roofInput.HoldId);
        var frameMaterial = Assert.Single(original.Materials, row => row.HoldId == frameInput.HoldId);
        Assert.Equal(("500", "{[0,1)}"), (roofMaterial.ItemCostMinor, roofMaterial.BasisSlots));
        Assert.Equal(("1500", "{[0,1)}"), (frameMaterial.ItemCostMinor, frameMaterial.BasisSlots));

        async Task CheckShares(string roofBasis, int frameShare, int roofShare)
        {
            var estimate = await Estimate();
            Assert.Equal((draft.PositionId, build.Posting.ProjectId, draft.OfferId, receipt.Revision, 1, 0),
                (estimate.PositionId, estimate.ProjectId, estimate.OfferId, estimate.DraftVersion, estimate.StockRevision,
                    estimate.InspectionVersion));
            Assert.False(estimate.OpeningMaterials);
            var allocation = estimate.Allocation;
            Assert.Equal(("USD", 10000, 0, "allocated"),
                (allocation.Currency, allocation.SaleMinor, allocation.UnallocatedMinor, allocation.Reason));
            Assert.Equal(2, allocation.Purchases.Count);
            Assert.Equal(10000, allocation.Purchases.Sum(purchase => purchase.ShareMinor));
            Assert.Equal(new ProjectPurchaseShare(frame.PurchaseId, frameMaterial.PurchaseReference, "1500", frameShare),
                Assert.Single(allocation.Purchases, purchase => purchase.PurchaseId == frame.PurchaseId));
            Assert.Equal(new ProjectPurchaseShare(roof.PurchaseId, roofMaterial.PurchaseReference, roofBasis, roofShare),
                Assert.Single(allocation.Purchases, purchase => purchase.PurchaseId == roof.PurchaseId));
        }

        await CheckShares("500", 7500, 2500);
        var receiving = new Receiving(db);
        Task<Receipt> Invoice(string kind, int amount, int revision) => receiving.Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = roof.PurchaseId, ExpectedRevision = revision,
            Currency = "USD", ComponentKind = kind, AmountMinor = amount, Source = "Fictional revised supplier invoice"
        }, Guid.NewGuid(), token);
        var freight = await Invoice("freight", 2000, roofInput.ExpectedRevision + 1);
        await CheckShares("1500", 5000, 5000);
        var discount = await Invoice("discount", 1000, freight.Revision);
        await CheckShares("1000", 6000, 4000);
        await CheckShares("1000", 6000, 4000);

        var after = await Evidence();
        Assert.Equal(original.Receipt, after.Receipt);
        Assert.Equal(original.RecordedAt, after.RecordedAt);
        Assert.Equal(original.Materials.Select(row => (row.HoldId, row.DeliveryId, row.BasisSlots, row.ItemCostMinor)).ToArray(),
            after.Materials.Select(row => (row.HoldId, row.DeliveryId, row.BasisSlots, row.ItemCostMinor)).ToArray());
        var frameStock = await fixture.PositionHolds(frame);
        var roofStock = await fixture.PositionHolds(roof);
        Assert.Equal((frameInput.ExpectedRevision + 1, 2, 0),
            (frameStock.PurchaseRevision, frameStock.LedgerQuantity, frameStock.ReservedQuantity));
        Assert.Equal((discount.Revision, 1, 0), (roofStock.PurchaseRevision, roofStock.LedgerQuantity, roofStock.ReservedQuantity));
        var history = await drafts.History(draft.PositionId, null, token);
        Assert.Equal((receipt.CommandId, 1, "create", 10000),
            (Assert.Single(history.Rows).CommandId, history.DraftVersion, history.Rows[0].Action, history.Rows[0].UnitPriceMinor));

        var day = DateOnly.FromDateTime(original.RecordedAt);
        var report = await new FinancialReports(db).Read(day, day.AddDays(1), token);
        var posted = report.Facts.Where(row => row.ExternalReference == build.Posting.ProjectId.ToString()).ToArray();
        Assert.Equal(2, posted.Count(row => row.Kind == "finished-build-material"));
        Assert.All(posted, row => Assert.Equal("basis-transfer", row.Basis));
        Assert.DoesNotContain(report.PurchaseTotals, row => row.PurchaseId == frame.PurchaseId || row.PurchaseId == roof.PurchaseId);
    }

    [Theory]
    [InlineData(null, "USD", "unknown-cost")]
    [InlineData(1000, "EUR", "different-currencies")]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedDraftDoesNotAttributeAnyPriceWhenConsumedMaterialIsUnknownOrInAnotherCurrency(
        int? roofCost, string roofCurrency, string reason)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var (build, _, _) = await AssembleForDraftEstimate(fixture, db, roofCost, roofCurrency, token);
        var draft = PrepareDraft(build);
        await new FinishedDrafts(db).Save(draft, Guid.NewGuid(), token);

        var estimate = await new BuildProjects(db).DraftEstimate(draft.PositionId, draft.OfferId, token);
        var allocation = estimate.Allocation;
        Assert.Equal(("USD", draft.UnitPriceMinor, draft.UnitPriceMinor, reason),
            (allocation.Currency, allocation.SaleMinor, allocation.UnallocatedMinor, allocation.Reason));
        Assert.Empty(allocation.Purchases);
        Assert.False(estimate.OpeningMaterials);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedDraftEstimateRequiresAnActiveOfferAndUsesTheCurrentInspection()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var projects = new BuildProjects(db);
        var drafts = new FinishedDrafts(db);
        var inspections = new FinishedInspections(db);
        var draft = PrepareDraft(build);
        var position = draft.PositionId;
        Task<FinishedDraftEstimate> Estimate(Guid offer) => projects.DraftEstimate(position, offer, token);
        Task<Receipt> SaveDraft(FinishedDraftCommand command) => drafts.Save(command, Guid.NewGuid(), token);

        await AssertDraftEstimateConflict(() => Estimate(draft.OfferId));
        await SaveDraft(draft);
        Assert.Equal(0, (await Estimate(draft.OfferId)).InspectionVersion);
        Assert.Equal(draft.UnitPriceMinor, (await Estimate(draft.OfferId)).Allocation.SaleMinor);
        await inspections.Save(ObserveFinished(position, 1, 0, build.Bin, 0, "missing"), Guid.NewGuid(), token);
        await AssertDraftEstimateConflict(() => Estimate(draft.OfferId));

        var clean = ObserveFinished(position, 1, 1, build.Bin, 1, "match", draft.SetContents) with { CloseReview = true };
        await inspections.Save(clean, Guid.NewGuid(), token);
        Assert.Equal(2, (await Estimate(draft.OfferId)).InspectionVersion);

        await SaveDraft(draft with
        {
            CommandId = Guid.NewGuid(), Action = "withdraw", ExpectedDraftVersion = 1, ExpectedInspectionVersion = 2
        });
        await AssertDraftEstimateConflict(() => Estimate(draft.OfferId));
        var replacement = PrepareDraft(build) with
        {
            ExpectedDraftVersion = 2, ExpectedInspectionVersion = 2, UnitPriceMinor = 1001
        };
        await SaveDraft(replacement);
        await AssertDraftEstimateConflict(() => Estimate(draft.OfferId));
        var estimate = await Estimate(replacement.OfferId);
        Assert.Equal((replacement.OfferId, 3, 1, 2, 1001, 0),
            (estimate.OfferId, estimate.DraftVersion, estimate.StockRevision, estimate.InspectionVersion,
                estimate.Allocation.SaleMinor, estimate.Allocation.UnallocatedMinor));
        Assert.Equal(1001, Assert.Single(estimate.Allocation.Purchases).ShareMinor);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedDraftEstimateFailsWhenItsCatalogOrBinIsNoLongerCurrent(bool renameCatalog)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var projects = new BuildProjects(db);
        var draft = PrepareDraft(build);
        await new FinishedDrafts(db).Save(draft, Guid.NewGuid(), token);
        Assert.Equal("allocated", (await projects.DraftEstimate(draft.PositionId, draft.OfferId, token)).Allocation.Reason);

        if (renameCatalog)
        {
            var evidence = await projects.UseEvidence(build.Posting.ProjectId, draft.PositionId, token);
            var catalog = evidence.OutputCatalog!;
            await fixture.Save(new CatalogCommand
            {
                CommandId = Guid.NewGuid(), Id = catalog.Id, ExpectedRevision = catalog.Revision,
                ItemType = catalog.ItemType, ItemNumber = catalog.ItemNumber, Name = "Renamed fictional finished station",
                Variant = catalog.Variant, ColorState = catalog.ColorState, ColorId = catalog.ColorId,
                Condition = catalog.Condition, Completeness = catalog.Completeness, Source = catalog.Source,
                License = catalog.License, Mapping = catalog.Mapping
            });
        }
        else
        {
            await new LocationRegistry(db).Archive(new LocationArchiveCommand
            {
                CommandId = Guid.NewGuid(), LocationId = build.Bin.Id, ExpectedRevision = 1, ConfirmedLabel = build.Bin.Code,
                ExpectedPhysicalQuantity = 1, ExpectedPositionCount = 1, Reason = "Fictional retired tray"
            }, Guid.NewGuid(), token);
        }
        await AssertDraftEstimateConflict(() => projects.DraftEstimate(draft.PositionId, draft.OfferId, token));
    }

    private static async Task AssertDraftEstimateConflict(Func<Task<FinishedDraftEstimate>> operation)
    {
        var fault = await Assert.ThrowsAsync<Fault>(operation);
        Assert.Equal((409, "finished_draft_conflict"), (fault.Status, fault.Code));
    }

    private static async Task<(MovableBuild Build, Position Frame, Position Roof)> AssembleForDraftEstimate(
        Fixture fixture, NpgsqlDataSource db, int? roofCost, string roofCurrency, CancellationToken token)
    {
        var frameItem = await fixture.Catalog("Fictional draft frame beam");
        var roofItem = await fixture.Catalog("Fictional draft roof tile");
        var product = await fixture.Save(Fixture.NewCatalog("Fictional finished lookout") with
            { ItemType = "set", Condition = "used", ColorId = null, ColorState = "not-applicable" });
        var (frameDelivery, frames) = await ReceiveCostLayer(db, frameItem, "USD", 4500m, 3);
        var (_, roofs) = await ReceiveCostLayer(db, roofItem, roofCurrency, roofCost, 2);
        var frame = Assert.Single(frames);
        var roof = Assert.Single(roofs);
        var plan = Plan(Line(frameItem, 1), Line(roofItem, 1)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var bin = await CustodyBin(db);
        var custody = new ProjectCustody(db);
        foreach (var source in new[] { frame, roof })
        {
            var held = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
            await custody.Save(CheckoutCommand(project, source, held, bin, 1), Guid.NewGuid(), token);
        }
        var posting = PersonalUse(await fixture.ReadProject(plan.Id)) with
            { Output = new ProjectOutput(product.EntityId, product.Revision, bin.Id, bin.Code, new(true, false)) };
        await new BuildProjects(db).RecordUse(posting, Guid.NewGuid(), token);
        return (new(posting, frameDelivery, frameItem, bin), frame, roof);
    }
}
