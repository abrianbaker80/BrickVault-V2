using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OpeningReviewRequiresTheExactCurrentRequirementAndCannotCreditReceiptOrUnadmittedStock()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var identity = Fixture.NewCatalog("Opening review specimen");
        var item = await fixture.Save(identity);
        var other = await fixture.Save(identity with { CommandId = Guid.NewGuid(), ColorId = 4 });
        await fixture.Receive(item, 2);
        var plan = Plan(Line(item, 3));
        var created = await fixture.Save(plan);
        var projects = new BuildProjects(db);
        Task<ProjectOpeningStock> Review(int revision, Guid id, int catalogRevision = 1) =>
            projects.OpeningStock(plan.Id, revision, id, catalogRevision, null, token);
        var seen = await Review(created.Revision, item.EntityId);
        Assert.Equal((plan.Id, created.Revision, item.EntityId, item.Revision),
            (seen.ProjectId, seen.ProjectRevision, seen.CatalogId, seen.CatalogRevision));
        Assert.True(seen.Complete);
        Assert.Empty(seen.Rows);
        Assert.Equal(0L, seen.MatchingPositions);
        Assert.Null(seen.NextAfter);
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => Review(created.Revision, other.EntityId))).Code);
        var paused = await fixture.Save(Edit(plan, created.Revision) with { Workflow = new("paused", "undecided") });
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => Review(created.Revision, item.EntityId))).Code);
        Assert.Empty((await Review(paused.Revision, item.EntityId)).Rows);
        var line = await fixture.ReadLine(plan.Id, item.EntityId);
        Assert.Equal((2L, 1), (line.AvailableQuantity, line.MissingQuantity));
        var archived = await fixture.Save(Edit(plan, paused.Revision) with { Archived = true });
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => Review(archived.Revision, item.EntityId))).Code);

        var second = Plan(Line(item, 1));
        var saved = await fixture.Save(second);
        var changed = await fixture.Save(identity with { CommandId = Guid.NewGuid(), Id = item.EntityId,
            ExpectedRevision = item.Revision, Name = "Revised specimen" });
        foreach (var revision in new[] { item.Revision, changed.Revision })
            Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => projects.OpeningStock(
                second.Id, saved.Revision, item.EntityId, revision, null, token))).Code);
    }
}
