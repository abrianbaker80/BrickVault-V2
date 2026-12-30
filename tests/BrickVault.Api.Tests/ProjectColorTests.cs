using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private const string ColorReason = "Fictional crossbeam needs a different color";

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FullColorSubstitutionMergesExistingDemandAndKeepsItsOriginalReview()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional crossbeam") with { Variant = "ribbed", ColorId = 7 };
        var original = await fixture.Save(identity);
        var targetIdentity = identity with { CommandId = Guid.NewGuid(), ColorId = 5 };
        var target = await fixture.Save(targetIdentity);
        var sourceStock = await fixture.Receive(original, 6);
        var targetStock = await fixture.Receive(target, 3);
        var plan = Plan(Line(original, 4), Line(target, 2));
        var project = await fixture.Save(plan);
        var hold = await fixture.Save(Hold(targetStock, plan.Name, 1, targetStock.Placement.Revision,
            new BuildProjectLink(plan.Id, project.Revision)));
        var before = await fixture.ReadProject(plan.Id);
        var sourceBefore = Assert.Single(before.Lines, line => line.Catalog.Id == original.EntityId);
        var targetBefore = Assert.Single(before.Lines, line => line.Catalog.Id == target.EntityId);

        var change = Substitute(plan, project.Revision, original, target, 4, Line(target, 6));
        var saved = await fixture.Save(change);
        Assert.Equal(2, saved.Revision);
        var after = await fixture.ReadProject(plan.Id);
        var merged = Assert.Single(after.Lines);
        Assert.Equal((target.EntityId, 6, 2L, 3),
            (merged.Catalog.Id, merged.Quantity, merged.AvailableQuantity, merged.MissingQuantity));
        Assert.Equal(Assert.Single(targetBefore.Holds), Assert.Single(merged.Holds));
        Assert.Equal((plan.Name, plan.Priority, plan.Notes, false), (after.Name, after.Priority, after.Notes, after.Archived));

        var later = await fixture.Save(Edit(change, saved.Revision) with { Priority = 8, Substitution = null });
        Assert.Equal(3, later.Revision);
        await fixture.Save(targetIdentity with { CommandId = Guid.NewGuid(), Id = target.EntityId,
            ExpectedRevision = target.Revision, Name = "Fictional revised crossbeam" });
        Assert.Equal(saved, await fixture.Save(change));
        var mismatch = await Assert.ThrowsAsync<Fault>(() => fixture.Save(change with
        {
            Substitution = change.Substitution! with { Reason = "Different review text" }
        }));
        Assert.Equal((409, "command_mismatch"), (mismatch.Status, mismatch.Code));

        var changes = await fixture.ReadColors(plan.Id, later.Revision);
        Assert.Equal((plan.Id, later.Revision, false), (changes.ProjectId, changes.ThroughRevision, changes.More));
        var review = Assert.Single(changes.Changes);
        Assert.Equal((saved.CommandId, saved.Revision), (review.CommandId, review.Revision));
        Assert.Equal(new ProjectColorChange(sourceBefore.Catalog, targetBefore.Catalog, 4, ColorReason), review.Change);
        var source = await fixture.PositionHolds(sourceStock);
        Assert.Equal((6, 0, sourceStock.Placement.Revision), (source.LedgerQuantity, source.ReservedQuantity, source.PurchaseRevision));
        Assert.Empty(source.Holds);
        var replacement = await fixture.PositionHolds(targetStock);
        Assert.Equal((3, 1, hold.Revision), (replacement.LedgerQuantity, replacement.ReservedQuantity, replacement.PurchaseRevision));
        Assert.Equal(hold.EntityId, Assert.Single(replacement.Holds).Id);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AStaleOriginalIsRejectedEvenWhenRemovedFromTheRevisedLines()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional clip") with { ColorId = 7 };
        var original = await fixture.Save(identity);
        var target = await fixture.Save(identity with { CommandId = Guid.NewGuid(), ColorId = 5 });
        var plan = Plan(Line(original, 2));
        var project = await fixture.Save(plan);
        var afterRename = await fixture.Save(identity with { Id = original.EntityId, ExpectedRevision = original.Revision,
            CommandId = Guid.NewGuid(), Name = "Fictional renamed clip" });

        var change = Substitute(plan, project.Revision, original, target, 2, Line(target, 2));
        await Conflict(() => fixture.Save(change));
        var current = await fixture.ReadProject(plan.Id);
        Assert.Equal(project.Revision, current.Revision);
        var line = Assert.Single(current.Lines);
        Assert.Equal((original.EntityId, original.Revision, afterRename.Revision, 2),
            (line.Catalog.Id, line.Catalog.Revision, line.CurrentRevision, line.Quantity));
        Assert.Empty((await fixture.ReadColors(plan.Id, current.Revision)).Changes);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ColorSubstitutionRejectsOtherIdentityDifferencesAndMixedEdits()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional strut") with { Variant = "ribbed", ColorId = 7 };
        var original = await fixture.Save(identity);
        var valid = identity with { ColorId = 5 };
        var unrelated = await fixture.Catalog("Fictional axle");
        var plan = Plan(Line(original, 2), Line(unrelated, 1));
        var project = await fixture.Save(plan);

        foreach (var invalidIdentity in new[]
        {
            valid with { Variant = "smooth" },
            valid with { Condition = "used" },
            valid with { Source = "Fictional different provenance" }
        })
        {
            var invalid = await fixture.Save(invalidIdentity with { CommandId = Guid.NewGuid() });
            var bad = Substitute(plan, project.Revision, original, invalid, 2, Line(invalid, 2), Line(unrelated, 1));
            Assert.Equal(400, (await Assert.ThrowsAsync<Fault>(() => fixture.Save(bad))).Status);
        }

        var target = await fixture.Save(valid with { CommandId = Guid.NewGuid() });
        var change = Substitute(plan, project.Revision, original, target, 2, Line(target, 2), Line(unrelated, 1));
        foreach (var mixed in new[]
        {
            change with { CommandId = Guid.NewGuid(), Name = "A different fictional plan" },
            change with { CommandId = Guid.NewGuid(), Priority = plan.Priority + 1 },
            change with { CommandId = Guid.NewGuid(), Notes = "Different fictional notes" },
            change with { CommandId = Guid.NewGuid(), Lines = [Line(target, 2), Line(unrelated, 2)] },
            change with { CommandId = Guid.NewGuid(), Lines = [Line(target, 3), Line(unrelated, 1)] }
        })
            Assert.Equal(400, (await Assert.ThrowsAsync<Fault>(() => fixture.Save(mixed))).Status);

        var unchanged = await fixture.ReadProject(plan.Id);
        Assert.Equal(project.Revision, unchanged.Revision);
        Assert.Equal(plan.Lines, unchanged.Lines.Select(line => new BuildProjectLineInput(line.Catalog.Id,
            line.Catalog.Revision, line.Quantity)).ToArray());
        Assert.Empty((await fixture.ReadColors(plan.Id, project.Revision)).Changes);
        Assert.Equal(2, (await fixture.Save(change)).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task SubstitutingOnlyUnheldDemandKeepsTheExactStockHold()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional brace") with { ColorId = 7 };
        var original = await fixture.Save(identity);
        var target = await fixture.Save(identity with { CommandId = Guid.NewGuid(), ColorId = 5 });
        var position = await fixture.Receive(original, 8);
        var plan = Plan(Line(original, 5));
        var project = await fixture.Save(plan);
        var linked = await fixture.Save(Hold(position, plan.Name, 3, position.Placement.Revision,
            new BuildProjectLink(plan.Id, project.Revision)));
        var before = Assert.Single((await fixture.ReadLine(plan.Id, original.EntityId)).Holds);
        var excessive = Substitute(plan, project.Revision, original, target, 3, Line(original, 2), Line(target, 3));
        await Conflict(() => fixture.Save(excessive));
        var change = Substitute(plan, project.Revision, original, target, 2, Line(original, 3), Line(target, 2));
        var saved = await fixture.Save(change);
        Assert.Equal(saved, await fixture.Save(change));

        var kept = await fixture.ReadLine(plan.Id, original.EntityId);
        Assert.Equal((3, 5L, 0), (kept.Quantity, kept.AvailableQuantity, kept.MissingQuantity));
        Assert.Equal(before, Assert.Single(kept.Holds));
        var replacement = await fixture.ReadLine(plan.Id, target.EntityId);
        Assert.Equal((2, 0L, 2), (replacement.Quantity, replacement.AvailableQuantity, replacement.MissingQuantity));
        Assert.Empty(replacement.Holds);
        var stock = await fixture.PositionHolds(position);
        Assert.Equal((8, 3, linked.Revision), (stock.LedgerQuantity, stock.ReservedQuantity, stock.PurchaseRevision));
        Assert.Equal(linked.EntityId, Assert.Single(stock.Holds).Id);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AHoldAndSubstitutionForTheSameFinalUnitCannotBothCommit()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional rail") with { ColorId = 7 };
        var original = await fixture.Save(identity);
        var target = await fixture.Save(identity with { CommandId = Guid.NewGuid(), ColorId = 5 });
        var position = await fixture.Receive(original, 1);
        var plan = Plan(Line(original, 1));
        var project = await fixture.Save(plan);
        var reserve = Hold(position, plan.Name, 1, position.Placement.Revision,
            new BuildProjectLink(plan.Id, project.Revision));
        var change = Substitute(plan, project.Revision, original, target, 1, Line(target, 1));

        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<Receipt?> Attempt(Func<Task<Receipt>> action)
        {
            await start.Task;
            try { return await action(); }
            catch (Fault error) when (error.Status == 409) { return null; }
        }
        var pendingHold = Attempt(() => fixture.Save(reserve));
        var pendingChange = Attempt(() => fixture.Save(change));
        start.SetResult();
        var completed = await Task.WhenAll(pendingHold, pendingChange);
        Assert.Single(completed, receipt => receipt is not null);

        var current = await fixture.ReadProject(plan.Id);
        var line = Assert.Single(current.Lines);
        var stock = await fixture.PositionHolds(position);
        var history = await fixture.ReadColors(plan.Id, current.Revision);
        Assert.Equal(1, stock.LedgerQuantity);
        if (completed[0] is { } hold)
        {
            Assert.Equal(project.Revision, current.Revision);
            Assert.Equal(original.EntityId, line.Catalog.Id);
            Assert.Equal(hold.EntityId, Assert.Single(line.Holds).HoldId);
            Assert.Equal(hold.EntityId, Assert.Single(stock.Holds).Id);
            Assert.Equal(hold.Revision, stock.PurchaseRevision);
            Assert.Empty(history.Changes);
        }
        else
        {
            var changed = completed[1]!;
            Assert.Equal(changed.Revision, current.Revision);
            Assert.Equal(target.EntityId, line.Catalog.Id);
            Assert.Empty(line.Holds);
            Assert.Empty(stock.Holds);
            Assert.Equal(position.Placement.Revision, stock.PurchaseRevision);
            Assert.Equal(changed.CommandId, Assert.Single(history.Changes).CommandId);
        }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task SubstitutionPreservesTheOrderOfOtherRequirements()
    {
        await using var fixture = Fixture.Create();
        var item = Fixture.NewCatalog("Fictional tile") with { ColorId = 7 };
        var original = await fixture.Save(item);
        var target = await fixture.Save(item with { CommandId = Guid.NewGuid(), ColorId = 5 });
        var first = Line(await fixture.Catalog("Fictional first axle"), 1);
        var second = Line(await fixture.Catalog("Fictional second axle"), 1);
        var plan = Plan(Line(original, 1), first, second);
        var project = await fixture.Save(plan);
        var reordered = Substitute(plan, project.Revision, original, target, 1, second, first, Line(target, 1));
        Assert.Equal(400, (await Assert.ThrowsAsync<Fault>(() => fixture.Save(reordered))).Status);
        Assert.Equal(project.Revision, (await fixture.ReadProject(plan.Id)).Revision);
        Assert.Empty((await fixture.ReadColors(plan.Id, project.Revision)).Changes);
        var valid = Substitute(plan, project.Revision, original, target, 1, first, second, Line(target, 1));
        Assert.Equal(2, (await fixture.Save(valid)).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ColorHistoryPagesStayOnTheDisplayedRevisionDuringFurtherEdits()
    {
        await using var fixture = Fixture.Create();
        var item = Fixture.NewCatalog("Fictional hinged panel") with { ColorId = 7 };
        var source = await fixture.Save(item);
        var target = await fixture.Save(item with { CommandId = Guid.NewGuid(), ColorId = 5 });
        var plan = Plan(Line(source, 1));
        var current = await fixture.Save(plan);

        async Task ChangeColor()
        {
            current = await fixture.Save(Substitute(plan, current.Revision, source, target, 1, Line(target, 1)));
            (source, target) = (target, source);
        }

        for (int i = 0; i < 26; ++i) await ChangeColor();
        var through = current.Revision;
        var first = await fixture.ReadColors(plan.Id, through);
        Assert.True(first.More);
        Assert.Equal(Enumerable.Range(3, 25).Reverse(), first.Changes.Select(row => row.Revision));
        await ChangeColor();
        var last = await fixture.ReadColors(plan.Id, through, first.Changes[^1].Revision);
        Assert.False(last.More);
        Assert.Equal(2, Assert.Single(last.Changes).Revision);
        Assert.Equal(through, (await fixture.ReadColors(plan.Id, through)).Changes[0].Revision);
        Assert.Empty((await fixture.ReadColors(plan.Id, 1)).Changes);
        Assert.Equal(404, (await Assert.ThrowsAsync<Fault>(() => fixture.ReadColors(plan.Id, current.Revision + 1))).Status);
    }

    private static BuildProjectCommand Substitute(BuildProjectCommand plan, int revision, Receipt original, Receipt target,
        int quantity, params BuildProjectLineInput[] lines) => Edit(plan, revision) with
    {
        Lines = lines,
        Substitution = new ProjectSubstitution(original.EntityId, original.Revision, target.EntityId, target.Revision,
            quantity, ColorReason)
    };
}
