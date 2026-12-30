using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OneFinishedSetConservesItsMaterialSlotsAndRequiresVerifiedContentsAndCapacity()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var trays = new BinStock(db);
        var register = new StockRegister(db);
        var part = await fixture.Catalog("Fictional platform");
        var identity = Fixture.NewCatalog("Fictional museum") with
            { ItemType = "set", Condition = "used", ColorId = null, ColorState = "not-applicable" };
        var set = await fixture.Save(identity);
        var (_, bins) = await ReceiveCostLayer(db, part, "USD", 1.1m, 3);
        var source = Assert.Single(bins);
        var plan = Plan(Line(part, 2)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var tray = await CustodyBin(db);
        var hold = await fixture.Save(Hold(source, plan.Name, 2, source.Placement.Revision, new(plan.Id, project.Revision)));
        await new ProjectCustody(db).Save(CheckoutCommand(project, source, hold, tray, 2), Guid.NewGuid(), token);
        var request = PersonalUse(await fixture.ReadProject(plan.Id));
        var target = new ProjectOutput(set.EntityId, set.Revision, tray.Id, tray.Code, new(true, false));
        var command = request with { Output = target };
        Task<Receipt> Submit(ProjectUseCommand body) => projects.RecordUse(body, Guid.NewGuid(), token);
        Task<BinStockSnapshot> Stock(Guid id) => trays.Snapshot(id, token, true, true);
        Task<StockRegisterPage> Search(string query, Guid? after = null) =>
            register.Search(query, null, null, null, after, 1, token, true, true);

        await Conflict(() => Submit(request));
        await Conflict(() => Submit(request with { Output = target with { SetContents = null } }));
        await Conflict(() => Submit(request with { Output = target with { CatalogRevision = 2 } }));
        await Conflict(() => Submit(request with { Output = target with { ConfirmedLocationCode = source.Code } }));
        await Conflict(() => Submit(request with { Output = target with { CatalogId = part.EntityId } }));
        await Conflict(() => Submit(command with { CommandId = source.Placement.EntityId }));
        await new LocationCapacities(db).Save(new LocationCapacityCommand
        {
            CommandId = Guid.NewGuid(), LocationId = source.LocationId, ExpectedRevision = 1,
            PieceLimit = 1, Reason = "Fictional full bin"
        }, Guid.NewGuid(), token);
        var full = await Assert.ThrowsAsync<Fault>(() => Submit(command with
            { Output = target with { LocationId = source.LocationId, ConfirmedLocationCode = source.Code } }));
        Assert.Equal("location_capacity_exceeded", full.Code);
        Assert.Equal(2, (await Stock(tray.Id)).PhysicalOnHand);
        Assert.Equal(request.Inputs, PersonalUse(await fixture.ReadProject(plan.Id)).Inputs);
        Assert.Empty((await Search(set.EntityId.ToString())).Rows);
        Assert.Equal(0, (await Search(plan.Id.ToString())).MatchingUnits);

        var replies = await Task.WhenAll(Submit(command), Submit(command));
        Assert.Equal(replies[0], replies[1]);
        await Conflict(() => Submit(command with { CommandId = Guid.NewGuid() }));
        await Conflict(() => Submit(command with { Output = target with { SetContents = new(false, false) } }));
        var done = await fixture.ReadProject(plan.Id);
        Assert.Equal(command.CommandId, done.UseCommandId);
        Assert.Equal(new ProjectWorkflow("completed", "resale"), done.Workflow);
        var posted = await projects.UseEvidence(plan.Id, command.CommandId, token, true);
        Assert.Equal(target, posted.Command.Output);
        Assert.Equal(identity.Name, posted.OutputCatalog!.Name);
        Assert.Equal("0.7", Assert.Single(posted.Materials).ItemCostMinor);
        Assert.Equal("project-output", (await projects.Movements(plan.Id, 2, null, token)).Entries.First().Kind);
        var bin = await Stock(tray.Id);
        Assert.Equal((1L, 0L, 0L), (bin.PhysicalOnHand, bin.BackedQuantity, bin.FreeToBackQuantity));
        Assert.Empty(bin.Layers);
        var unit = Assert.Single(bin.FinishedInventory!);
        Assert.Equal((command.CommandId, target.SetContents, plan.Id), (unit.PositionId, unit.SetContents, unit.ProjectId));
        var search = await Search(identity.ItemNumber);
        Assert.Equal((1L, 1L), (search.MatchingPositions, search.MatchingUnits));
        Assert.Equal(unit, Assert.Single(search.Finished!.Rows));
        Assert.Equal(unit, Assert.Single((await Search(unit.PositionId.ToString())).Finished!.Rows));
        Assert.Empty((await Search(plan.Id.ToString(), unit.PositionId)).Finished!.Rows);
        Assert.Equal(1, (await Stock(source.LocationId)).PhysicalOnHand);

        await fixture.Save(identity with { CommandId = Guid.NewGuid(), Id = set.EntityId,
            ExpectedRevision = set.Revision, Name = "Renamed catalog museum" });
        await fixture.Save(plan with { CommandId = Guid.NewGuid(), Archived = true, ExpectedRevision = 2, Workflow = done.Workflow });
        Assert.Equal(unit, Assert.Single((await Stock(tray.Id)).FinishedInventory!));
        Assert.Equal(replies[0], await Submit(command));
        await new Receiving(db).Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, ExpectedRevision = request.Inputs[0].ExpectedRevision + 1,
            Currency = "USD", ComponentKind = "freight", AmountMinor = 5, Source = "Fictional late freight"
        }, Guid.NewGuid(), token);
        var day = DateOnly.FromDateTime(posted.RecordedAt);
        var report = await new FinancialReports(db).Read(day, day.AddDays(1), token);
        var valued = Assert.Single(report.FinishedInventory!, row => row.PositionId == unit.PositionId);
        Assert.Equal(new FinishedValueCost("USD", "0.7", "3", true), Assert.Single(valued.Costs));
        var facts = report.Facts.Where(f => f.ExternalReference == plan.Id.ToString()).ToArray();
        Assert.Equal(0.007m, Assert.Single(facts, f => f.Kind == "finished-build-material").Amount);
        Assert.Equal(0.03m, Assert.Single(facts, f => f.Kind == "finished-build-adjustment").Amount);
        Assert.All(facts, f => Assert.Equal("basis-transfer", f.Basis));
        Assert.DoesNotContain(report.PurchaseTotals, row => row.PurchaseId == source.PurchaseId);
    }
}
