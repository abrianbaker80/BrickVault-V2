using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private static ProjectUseCommand PersonalUse(BuildProjectRow project) =>
        new(Guid.NewGuid(), project.Id, project.Revision, true,
            project.Lines.SelectMany(line => line.Holds).OrderBy(hold => hold.HoldId)
                .Select(hold => new ProjectUseInput(hold.HoldId, hold.PositionId, hold.LocationId, hold.Code,
                    hold.PurchaseId, hold.PurchaseRevision!.Value, hold.RemainingQuantity)).ToArray());

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PersonalUseRetiresDisjointSlotsOnceAcrossBinsAndAssignsLaterFreightToTheSamePieces()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var custody = new ProjectCustody(db);
        var item = await fixture.Catalog("Fictional platform plate");
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 1.1m, 2, 1);
        var plan = Plan(Line(item, 2)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var revision = bins.Last().Placement.Revision;
        foreach (var source in bins)
        {
            var hold = await fixture.Save(Hold(source, plan.Name, 1, revision, new(plan.Id, project.Revision)));
            var check = CheckoutCommand(project, source, hold, await CustodyBin(db), 1);
            revision = (await custody.Save(check, Guid.NewGuid(), token)).Revision;
        }
        var use = PersonalUse(await fixture.ReadProject(plan.Id));
        Assert.Equal(2, use.Inputs.Length);
        Assert.All(use.Inputs, row => Assert.Equal(revision, row.ExpectedRevision));
        var preview = Assert.Single((await projects.MaterialCosts(plan.Id, 1, token)).Receipts);
        Assert.Equal("0.7", preview.ItemCostMinor);
        Task<Receipt> Submit(ProjectUseCommand command) => projects.RecordUse(command, Guid.NewGuid(), token);
        var receipts = await Task.WhenAll(Submit(use), Submit(use));
        var result = receipts[0];
        Assert.Equal(result, receipts[1]);
        Assert.Equal((use.CommandId, plan.Id, 2, "project-use"), (result.CommandId, result.EntityId, result.Revision, result.Kind));
        await Conflict(() => Submit(use with { CommandId = Guid.NewGuid() }));
        await Conflict(() => Submit(use with { Inputs = [use.Inputs[0]] }));
        var done = await fixture.ReadProject(plan.Id);
        Assert.Equal(use.CommandId, done.UseCommandId);
        Assert.Equal(new ProjectWorkflow("completed", "personal"), done.Workflow);
        Assert.Empty(Assert.Single(done.Lines).Holds);
        var events = (await projects.Movements(plan.Id, 2, null, token)).Entries;
        Assert.Equal(2, events.Count(e => e.Kind == "project-use" && e.Quantity == 1 && e.ProjectRevision == 2));
        Assert.Equal(2, (await projects.Movements(plan.Id, 1, null, token)).Entries.Count);
        await Conflict(() => fixture.Save(plan with { CommandId = Guid.NewGuid(), ExpectedRevision = 2 }));
        await Conflict(() => fixture.Save(plan with { CommandId = Guid.NewGuid(), ExpectedRevision = 2,
            Workflow = new("completed", "resale") }));
        await Conflict(() => fixture.Save(plan with { CommandId = Guid.NewGuid(), ExpectedRevision = 2,
            Name = "Edited after posting", Workflow = done.Workflow }));
        await fixture.Save(plan with { CommandId = Guid.NewGuid(), ExpectedRevision = 2, Archived = true, Workflow = done.Workflow });

        Task<ProjectUseEvidence> Evidence() => projects.UseEvidence(plan.Id, use.CommandId, token);
        var proof = await Evidence();
        Assert.Null(proof.Sources);
        var original = Assert.Single((await projects.UseEvidence(plan.Id, use.CommandId, token, true)).Sources!);
        Assert.Equal(("USD", "verified"), (original.Currency, original.Reason));
        var originalCost = Assert.Single(original.Purchases);
        Assert.Equal(new ProjectSourcePurchase(bins[0].PurchaseId, proof.Materials[0].PurchaseReference, "0.7", "0"), originalCost);
        Assert.Equal(result, proof.Receipt);
        Assert.Equal(use.Inputs, proof.Command.Inputs);
        Assert.Equal(["{[0,1)}", "{[1,2)}"], proof.Materials.Select(x => x.BasisSlots).ToArray());
        Assert.Equal(["0.3", "0.4"], proof.Materials.Select(x => x.ItemCostMinor).ToArray());
        Assert.All(proof.Materials, x => Assert.Equal((delivery.EntityId, "0", true), (x.DeliveryId, x.AdjustmentMinor, x.AdjustmentsComplete)));
        var wrong = await Assert.ThrowsAsync<Fault>(() => projects.UseEvidence(Guid.NewGuid(), use.CommandId, token));
        Assert.Equal(404, wrong.Status);

        var purchaseId = bins[0].PurchaseId;
        var freight = await new Receiving(db).Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchaseId, ExpectedRevision = revision + 2,
            Currency = "USD", ComponentKind = "freight", AmountMinor = 5, Source = "Fictional late freight charge"
        }, Guid.NewGuid(), token);
        Assert.Equal(revision + 3, freight.Revision);
        var updated = await projects.UseEvidence(plan.Id, use.CommandId, token, true);
        Assert.Equal(originalCost with { AdjustmentMinor = "3" }, Assert.Single(Assert.Single(updated.Sources!).Purchases));
        Assert.Equal(proof.RecordedAt, updated.RecordedAt);
        Assert.Equal(proof.Command.Inputs, updated.Command.Inputs);
        Assert.Equal(["1", "2"], updated.Materials.Select(x => x.AdjustmentMinor).ToArray());
        Assert.Equal(proof.Materials.Select(x => x.ItemCostMinor), updated.Materials.Select(x => x.ItemCostMinor));
        var day = DateOnly.FromDateTime(proof.RecordedAt);
        var report = await new FinancialReports(db).Read(day, day.AddDays(1), token);
        var stock = Assert.Single(report.Inventory, row => row.DeliveryId == delivery.EntityId);
        Assert.Equal((1, 0.004m, 0.02m), (stock.OpenQuantity, stock.RemainingItemCost, stock.RemainingLandedAdjustment));
        var facts = report.Facts.Where(row => row.ExternalReference == plan.Id.ToString()).ToArray();
        Assert.All(facts, f => Assert.Equal("basis-transfer", f.Basis));
        Assert.Equal(0.007m, facts.Where(f => f.Kind == "personal-build-material").Sum(f => f.Amount));
        Assert.Equal(0.03m, facts.Where(f => f.Kind == "personal-build-adjustment").Sum(f => f.Amount));
        Assert.DoesNotContain(report.PurchaseTotals, row => row.PurchaseId == purchaseId);
        var lots = new StockReceiptLots(db);
        var legacy = await Assert.ThrowsAsync<Fault>(() => lots.Read(delivery.EntityId, null, null, 25, 25, token));
        Assert.Equal(426, legacy.Status);
        var lot = await lots.Read(delivery.EntityId, null, null, 25, 25, token, true, true, true, true, true, true, true);
        Assert.Equal((1, 0, 0.4m), (lot.CurrentOnHandQuantity, lot.HeldQuantity, lot.RemainingItemCostMinor));
        Assert.Equal(2, lot.PartOut!.ConsumedQuantity);
        Assert.Equal(0.7m, lot.PartOut.ConsumedItemCostMinor);
        Assert.Equal(2, lot.Events.Count(e => e.Event is { Kind: "hold-release", PhysicalDelta: -1, ReservedDelta: -1 }));
        Assert.Equal(result, await Submit(use));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PersonalUseNeedsEveryCheckoutAndRejectsStaleOrInaccuratePhysicalEvidenceWithoutPartialWrites()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var item = await fixture.Catalog("Fictional mixed purchase wheel");
        var (_, known) = await ReceiveCostLayer(db, item, "USD", 0.1m, 1);
        var (_, unknown) = await ReceiveCostLayer(db, item, "EUR", null, 1);
        var plan = Plan(Line(item, 2)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var bin = await CustodyBin(db);
        Task<Receipt> Submit(ProjectUseCommand command) => projects.RecordUse(command, Guid.NewGuid(), token);
        foreach (var source in new[] { known.Single(), unknown.Single() })
        {
            var hold = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
            var incomplete = PersonalUse(await fixture.ReadProject(plan.Id));
            await Conflict(() => Submit(incomplete));
            await new ProjectCustody(db).Save(CheckoutCommand(project, source, hold, bin, 1), Guid.NewGuid(), token);
        }
        var use = PersonalUse(await fixture.ReadProject(plan.Id));
        var first = use.Inputs[0];
        var second = use.Inputs[1];
        foreach (var altered in new[] { second with { Quantity = 2 }, second with { ConfirmedLocationCode = "OTHER" },
            second with { ExpectedRevision = second.ExpectedRevision - 1 }, second with { PurchaseId = first.PurchaseId },
            second with { PositionId = first.PositionId }, second with { LocationId = Guid.NewGuid() } })
            await Conflict(() => Submit(use with { Inputs = [first, altered] }));
        await Conflict(() => Submit(use with { Inputs = [first] }));
        await Conflict(() => Submit(use with { ProjectRevision = 2 }));
        foreach (var invalid in new[] { use with { Confirmed = false }, use with { Inputs = [first, first] },
            use with { Inputs = [second, first] }, use with { Inputs = [] } })
            Assert.Equal(400, (await Assert.ThrowsAsync<Fault>(() => Submit(invalid))).Status);
        Assert.Equal(use.Inputs, PersonalUse(await fixture.ReadProject(plan.Id)).Inputs);
        var alternate = "Desk-" + Guid.NewGuid().ToString("N")[..10];
        await new LocationRegistry(db).Save(new LocationLabelCommand
        {
            CommandId = Guid.NewGuid(), LocationId = bin.Id, ExpectedRevision = 1, Label = alternate
        }, Guid.NewGuid(), token);
        var scanned = alternate.ToLowerInvariant();
        use = use with { Inputs = use.Inputs.Select(row => row with { ConfirmedLocationCode = scanned }).ToArray() };
        Assert.Equal(await Submit(use), await Submit(use));
        var evidence = await projects.UseEvidence(plan.Id, use.CommandId, token, true);
        var euros = Assert.Single(evidence.Sources!, s => s.Currency == "EUR");
        Assert.Equal("unknown-cost", euros.Reason);
        Assert.Empty(euros.Purchases);
        var dollars = Assert.Single(evidence.Sources!, s => s.Currency == "USD");
        Assert.Equal("verified", dollars.Reason);
        Assert.Equal("0.1", Assert.Single(dollars.Purchases).ItemCostMinor);
        Assert.Equal("0.1", Assert.Single(evidence.Materials, m => m.Currency == "USD").ItemCostMinor);
        Assert.Null(Assert.Single(evidence.Materials, m => m.Currency == "EUR").ItemCostMinor);
        Assert.Equal(use.Inputs, evidence.Command.Inputs);
    }

    [Theory]
    [InlineData("planned", "personal")]
    [InlineData("paused", "personal")]
    [InlineData("in-progress", "resale")]
    [InlineData("in-progress", "undecided")]
    [Trait("Requires", "PostgreSQL")]
    public async Task RecordingPersonalUseCannotOverrideTheSavedChoiceOrStatus(string status, string use)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional build beam");
        var source = await fixture.Receive(item, 1);
        var plan = Plan(Line(item, 1)) with { Workflow = new(status, use) };
        var project = await fixture.Save(plan);
        var hold = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
        await new ProjectCustody(db).Save(CheckoutCommand(project, source, hold, await CustodyBin(db), 1), Guid.NewGuid(), token);
        var request = PersonalUse(await fixture.ReadProject(plan.Id));
        await Conflict(() => new BuildProjects(db).RecordUse(request, Guid.NewGuid(), token));
        Assert.Equal(request.Inputs, PersonalUse(await fixture.ReadProject(plan.Id)).Inputs);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task NameOnlyChangeAllowsReviewedReturnButCannotAuthorizeUseOrAChangedIdentity()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var original = Fixture.NewCatalog("Fictional tower panel");
        var item = await fixture.Save(original);
        var source = await fixture.Receive(item, 2);
        var (project, tray, holdId) = await CheckoutForException(fixture, db, item, source, 2);
        var projects = new BuildProjects(db);
        var custody = new ProjectCustody(db);
        var use = PersonalUse(await fixture.ReadProject(project.EntityId));
        var renamed = await fixture.Save(original with { CommandId = Guid.NewGuid(), ExpectedRevision = 1,
            Id = item.EntityId, Name = "Fictional tower side panel" });
        await Conflict(() => projects.RecordUse(use, Guid.NewGuid(), token));
        var command = new ProjectCustodyCommand
        {
            CommandId = Guid.NewGuid(), Action = "return", Inspected = true, ProjectId = project.EntityId,
            ProjectRevision = project.Revision, PurchaseId = tray.PurchaseId, ExpectedRevision = tray.Placement.Revision,
            HoldId = holdId, SourcePlacementId = tray.Placement.EntityId, SourceLocationId = tray.LocationId,
            ConfirmedSourceLocationCode = tray.Code, DestinationLocationId = source.LocationId,
            ConfirmedDestinationLocationCode = source.Code, Quantity = 1, ReviewedCatalogRevision = renamed.Revision
        };
        Task<Receipt> Save(ProjectCustodyCommand request) => custody.Save(request, Guid.NewGuid(), token);
        await Conflict(() => Save(command with { ReviewedCatalogRevision = null }));
        await Conflict(() => Save(command with { ReviewedCatalogRevision = renamed.Revision + 1 }));
        var returned = await Save(command);
        var evidence = await custody.Get(project.EntityId, command.CommandId, token);
        Assert.Equal(command, evidence.Command);
        Assert.Equal(returned, evidence.Receipt);
        var changed = await fixture.Save(original with { CommandId = Guid.NewGuid(), ExpectedRevision = renamed.Revision,
            Id = item.EntityId, Name = "Fictional panel with changed color", ColorId = 5 });
        var remaining = command with { CommandId = Guid.NewGuid(), ExpectedRevision = returned.Revision };
        await Conflict(() => Save(remaining));
        await Conflict(() => Save(remaining with { ReviewedCatalogRevision = changed.Revision }));
        var held = Assert.Single((await fixture.ReadLine(project.EntityId, item.EntityId)).Holds);
        Assert.Equal((1, returned.Revision, false), (held.RemainingQuantity, held.PurchaseRevision, held.Credited));
        Assert.Equal(returned, await Save(command));
    }
}
