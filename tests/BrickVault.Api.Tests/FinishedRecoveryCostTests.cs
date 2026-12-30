using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task LateFreightWhileMissingFollowsOnlyTheLostMaterialSlotsAndReversesOnce()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var input = Assert.Single(build.Posting.Inputs);
        var id = build.Posting.CommandId;
        var day = DateOnly.FromDateTime((await new BuildProjects(db).UseEvidence(build.Posting.ProjectId, id, token)).RecordedAt);
        Task<FinancialReport> Report() => new FinancialReports(db).Read(day, day.AddDays(1), token);
        var events = new FinishedDispositions(db);
        var witness = await new FinishedInspections(db).Save(ObserveFinished(id, 1, 0, build.Bin, 0, "missing"), Guid.NewGuid(), token);
        var loss = await events.Save(Disposition(id, 1, 1, "loss", witness.CommandId, build.Bin, build.Bin, "missing"),
            Guid.NewGuid(), token);
        Task<Receipt> Freight(int prior) => new Receiving(db).Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = input.PurchaseId, ExpectedRevision = prior,
            Currency = "USD", ComponentKind = "freight", AmountMinor = 5, Source = "Fictional late freight"
        }, Guid.NewGuid(), token);
        var absent = await Report();
        Assert.True(absent.HasFinishedDispositions);
        Assert.DoesNotContain(absent.FinishedInventory ?? [], f => f.PositionId == id);
        var lost = Assert.Single(absent.Facts, f => f.EvidenceId == loss.CommandId && f.Kind == "finished-loss");
        Assert.Equal(0.007m, lost.Amount);
        Assert.Equal(input.PurchaseId, lost.PurchaseId);
        Assert.Equal(2, lost.Quantity);
        var charge = await Freight(input.ExpectedRevision + 1);
        var missing = await Report();
        var freight = Assert.Single(missing.Facts, f => f.EvidenceId == loss.CommandId && f.Kind == "finished-loss-adjustment");
        Assert.Equal(0.03m, freight.Amount);
        Assert.Equal(lost.Slots, freight.Slots);
        Assert.True(freight.OccurredAt >= lost.OccurredAt);

        var found = Disposition(id, 2, 1, "recover", loss.CommandId, build.Bin, build.Bin, "match", build.Posting.Output!.SetContents);
        var receipt = await events.Save(found, Guid.NewGuid(), token);
        Assert.Equal(receipt, await events.Save(found, Guid.NewGuid(), token));
        var restored = await Report();
        var unit = Assert.Single(restored.FinishedInventory!, f => f.PositionId == id);
        Assert.Equal("available", unit.Disposition!.State);
        Assert.Equal(new FinishedValueCost("USD", "0.7", "3", true), Assert.Single(unit.Costs));
        var recovery = Assert.Single(restored.Facts, f => f.EvidenceId == found.CommandId && f.Kind == "finished-recovery");
        Assert.Equal(-lost.Amount, recovery.Amount);
        Assert.Equal(lost.Slots, recovery.Slots);
        Assert.Equal(-freight.Amount, Assert.Single(restored.Facts, f =>
            f.EvidenceId == found.CommandId && f.Kind == "finished-loss-adjustment").Amount);
        await Freight(charge.Revision);
        var subsequent = await Report();
        var lifecycle = subsequent.Facts.Where(f => f.ExternalReference == loss.CommandId.ToString()).ToArray();
        Assert.Equal(4, lifecycle.Length);
        Assert.Equal(0m, lifecycle.Sum(f => f.Amount));
        Assert.All(lifecycle, f => Assert.Equal("basis-transfer", f.Basis));
        Assert.DoesNotContain(subsequent.PurchaseTotals, p => p.PurchaseId == input.PurchaseId);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MixedCurrencyAndUnknownDonorsStaySeparateAcrossRepeatedLossAndQuarantinedRecovery()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var part = await fixture.Catalog("Fictional axle");
        var product = await fixture.Catalog("Fictional axle assembly");
        var (_, paid) = await ReceiveCostLayer(db, part, "USD", 0.1m, 1);
        var (_, unknown) = await ReceiveCostLayer(db, part, "EUR", null, 1);
        var plan = Plan(Line(part, 2)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var bin = await CustodyBin(db);
        foreach (var source in new[] { paid.Single(), unknown.Single() })
        {
            var hold = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
            await new ProjectCustody(db).Save(CheckoutCommand(project, source, hold, bin, 1), Guid.NewGuid(), token);
        }
        var projects = new BuildProjects(db);
        var build = PersonalUse(await fixture.ReadProject(plan.Id)) with
            { Output = new ProjectOutput(product.EntityId, product.Revision, bin.Id, bin.Code) };
        var id = (await projects.RecordUse(build, Guid.NewGuid(), token)).CommandId;
        var day = DateOnly.FromDateTime((await projects.UseEvidence(plan.Id, id, token)).RecordedAt);
        var events = new FinishedDispositions(db);
        for (int cycle = 0; cycle < 2; cycle++)
        {
            var revision = 1 + 2 * cycle;
            var count = await new FinishedInspections(db).Save(ObserveFinished(id, revision, cycle, bin, 0, "missing"),
                Guid.NewGuid(), token);
            var loss = await events.Save(Disposition(id, revision, cycle + 1, "loss", count.CommandId, bin, bin, "missing"),
                Guid.NewGuid(), token);
            await events.Save(Disposition(id, revision + 1, cycle + 1, "recover", loss.CommandId, bin, bin, "uncertain"),
                Guid.NewGuid(), token);
            var report = await new FinancialReports(db).Read(day, day.AddDays(1), token);
            var row = Assert.Single(report.FinishedInventory!, f => f.PositionId == id);
            Assert.Equal("quarantined", row.Disposition!.State);
            Assert.Equal(loss.CommandId, row.Disposition.LossId);
            Assert.Equal(2, row.Costs.Count);
            Assert.Null(Assert.Single(row.Costs, c => c.Currency == "EUR").KnownItemMinor);
            Assert.Equal("0.1", Assert.Single(row.Costs, c => c.Currency == "USD").KnownItemMinor);
            var facts = report.Facts.Where(f => f.ExternalReference == loss.CommandId.ToString()
                && f.Kind is "finished-loss" or "finished-recovery").ToArray();
            Assert.Equal(4, facts.Length);
            Assert.Equal(2, facts.Select(f => f.PurchaseId).Distinct().Count());
            Assert.All(facts.Where(f => f.Currency == "EUR"), f => Assert.Null(f.Amount));
            Assert.Equal(0.001m, Assert.Single(facts, f => f.Currency == "USD" && f.Kind == "finished-loss").Amount);
            Assert.Equal(-0.001m, Assert.Single(facts, f => f.Currency == "USD" && f.Kind == "finished-recovery").Amount);
        }
    }
}
