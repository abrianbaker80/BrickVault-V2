using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PauseOnlyRetainsTheExactOriginalCatalogAndDoesNotCreditAStaleHold()
    {
        await using var fixture = Fixture.Create();
        var identity = Fixture.NewCatalog("Fictional bracket");
        var item = await fixture.Save(identity);
        var source = await fixture.Receive(item, 5);
        var plan = Plan(Line(item, 3)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var hold = await fixture.Save(Hold(source, plan.Name, 2, source.Placement.Revision, new(plan.Id, project.Revision)));
        await fixture.Save(identity with { Id = item.EntityId, ExpectedRevision = item.Revision,
            CommandId = Guid.NewGuid(), Name = "Revised bracket" });
        var pause = Edit(plan, project.Revision) with { Workflow = new("paused", "resale") };
        await Conflict(() => fixture.Save(pause with { Lines = [Line(item, 4)] }));
        await Conflict(() => fixture.Save(pause with { Workflow = new("paused", "personal") }));
        await Conflict(() => fixture.Save(pause with { Notes = "Also changing notes" }));
        var saved = await fixture.Save(pause);
        Assert.Equal(saved, await fixture.Save(pause));
        var line = await fixture.ReadLine(plan.Id, item.EntityId);
        Assert.Equal(1, line.Catalog.Revision);
        Assert.Equal(2, line.CurrentRevision);
        var held = Assert.Single(line.Holds!);
        Assert.Equal(hold.EntityId, held.HoldId);
        Assert.Equal(2, held.RemainingQuantity);
        Assert.False(held.Credited);
        await Conflict(() => fixture.Save(Edit(plan, saved.Revision)));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task LegacyProjectEditsInheritWorkflowAndExactReceiptsStillReplay()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional bridge deck");
        var plan = Plan(Line(item, 3));
        Assert.False(JsonSerializer.SerializeToElement(plan, Wire.Json).TryGetProperty("workflow", out _));
        var original = await fixture.Save(plan);
        Assert.Equal(new ProjectWorkflow("planned", "undecided"), (await fixture.ReadProject(plan.Id)).Workflow);

        var started = Edit(plan, original.Revision) with { Workflow = new("in-progress", "resale") };
        var startReceipt = await fixture.Save(started);
        var legacyEdit = Edit(plan, startReceipt.Revision) with { Name = "Renamed fictional bridge" };
        var renamed = await fixture.Save(legacyEdit);
        Assert.Equal(original, await fixture.Save(plan));
        Assert.Equal(startReceipt, await fixture.Save(started));
        Assert.Equal(renamed, await fixture.Save(legacyEdit));
        var mismatch = await Assert.ThrowsAsync<Fault>(() =>
            fixture.Save(started with { Workflow = new("in-progress", "personal") }));
        Assert.Equal((409, "command_mismatch"), (mismatch.Status, mismatch.Code));
        var current = await fixture.ReadProject(plan.Id);
        Assert.Equal((renamed.Revision, legacyEdit.Name, started.Workflow),
            (current.Revision, current.Name, current.Workflow));

        var history = await fixture.ReadHistory(plan.Id, renamed.Revision);
        Assert.False(history.More);
        Assert.Equal(new[] { renamed.CommandId, startReceipt.CommandId, original.CommandId },
            history.Entries.Select(row => row.CommandId));
        Assert.Equal(started.Workflow, history.Entries[0].Workflow);
        Assert.Equal(started.Workflow, history.Entries[1].Workflow);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task CompletionRequiresTheLinkedHoldToBeReleasedAndLeavesSameNameStockAlone()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional personal model");
        var source = await fixture.Receive(item, 5);
        var plan = Plan(Line(item, 3)) with { Workflow = new("planned", "personal") };
        var project = await fixture.Save(plan);
        var standalone = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision));
        var reserve = Hold(source, plan.Name, 2, standalone.Revision, new(plan.Id, project.Revision));
        var held = await fixture.Save(reserve);

        var started = Edit(plan, project.Revision) with { Workflow = new("in-progress", "personal") };
        var startReceipt = await fixture.Save(started);
        var paused = Edit(started, startReceipt.Revision) with { Workflow = new("paused", "personal") };
        var pauseReceipt = await fixture.Save(paused);
        Assert.Equal(paused.Workflow, (await fixture.ReadProject(plan.Id)).Workflow);
        var working = await fixture.Save(Edit(started, pauseReceipt.Revision));
        var complete = Edit(started, working.Revision) with { Workflow = new("completed", "personal") };
        await Conflict(() => fixture.Save(complete));
        var partial = await fixture.Save(Release(source, held, held.Revision, 1));
        await Conflict(() => fixture.Save(complete));
        var stock = await fixture.PositionHolds(source);
        Assert.Equal((5, 2, partial.Revision), (stock.LedgerQuantity, stock.ReservedQuantity, stock.PurchaseRevision));
        Assert.Equal(1, Assert.Single(stock.Holds, row => row.Id == held.EntityId).RemainingQuantity);
        Assert.Equal(working.Revision, (await fixture.ReadProject(plan.Id)).Revision);

        var released = await fixture.Save(Release(source, held, partial.Revision, 1));
        var completed = await fixture.Save(complete);
        Assert.Equal(completed, await fixture.Save(complete));
        await Conflict(() => fixture.Save(Hold(source, plan.Name, 1, released.Revision, new(plan.Id, completed.Revision))));
        Assert.Equal(held, await fixture.Save(reserve));
        Assert.Equal(complete.Workflow, (await fixture.ReadProject(plan.Id)).Workflow);
        var after = await fixture.PositionHolds(source);
        Assert.Equal((5, 1, released.Revision), (after.LedgerQuantity, after.ReservedQuantity, after.PurchaseRevision));
        var retained = Assert.Single(after.Holds, row => row.Id == standalone.EntityId);
        Assert.Null(retained.Project);
        Assert.Equal(1, retained.RemainingQuantity);
        Assert.Equal(0, Assert.Single(after.Holds, row => row.Id == held.EntityId).RemainingQuantity);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task InvalidWorkflowValuesLeaveTheRecordedProjectRevisionUntouched()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional chassis");
        var plan = Plan(Line(item, 1)) with { Workflow = new("planned", "undecided") };
        var saved = await fixture.Save(plan);
        foreach (var invalid in new[]
        {
            new ProjectWorkflow("started", "personal"), new ProjectWorkflow("paused", "sale"),
            new ProjectWorkflow("", "undecided"), new ProjectWorkflow("in-progress", "")
        })
        {
            var edit = Edit(plan, saved.Revision) with { Workflow = invalid };
            var error = await Assert.ThrowsAsync<Fault>(() => fixture.Save(edit));
            Assert.Equal(400, error.Status);
        }
        var project = await fixture.ReadProject(plan.Id);
        Assert.Equal((saved.CommandId, saved.Revision, plan.Workflow), (project.CommandId, project.Revision, project.Workflow));
        Assert.Equal(saved.CommandId, Assert.Single((await fixture.ReadHistory(plan.Id, saved.Revision)).Entries).CommandId);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ProjectHistoryPagesKeepTheirReviewedRevisionNamesStatusesAndAuditTimes()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional history panel");
        var plan = Plan(Line(item, 1)) with { Workflow = new("planned", "personal") };
        var expected = new List<(Guid CommandId, int Revision, string Name, bool Archived, ProjectWorkflow? Workflow)>();
        for (var revision = 1; revision <= 27; revision++)
        {
            var status = revision == 1 ? "planned" : revision % 2 == 0 ? "in-progress" : "paused";
            plan = Edit(plan, revision - 1) with { Name = $"Fictional panel {revision}", Workflow = new(status, "personal") };
            var receipt = await fixture.Save(plan);
            expected.Add((receipt.CommandId, receipt.Revision, plan.Name, plan.Archived, plan.Workflow));
        }
        var first = await fixture.ReadHistory(plan.Id, 27);
        Assert.Equal((plan.Id, 27, true), (first.ProjectId, first.ThroughRevision, first.More));
        Assert.Equal(Enumerable.Range(3, 25).Reverse(), first.Entries.Select(row => row.Revision));
        var archive = await fixture.Save(Edit(plan, 27) with { Archived = true });
        var pinned = await fixture.ReadHistory(plan.Id, first.ThroughRevision);
        Assert.Equal(first.Entries.ToArray(), pinned.Entries.ToArray());
        var older = await fixture.ReadHistory(plan.Id, first.ThroughRevision, first.Entries[^1].Revision);
        Assert.Equal((plan.Id, 27, false), (older.ProjectId, older.ThroughRevision, older.More));
        var combined = first.Entries.Concat(older.Entries).ToArray();
        Assert.Equal(expected.AsEnumerable().Reverse(), combined.Select(row =>
            (row.CommandId, row.Revision, row.Name, row.Archived, row.Workflow)));
        foreach (var row in new[] { combined[0], combined[^1] })
            Assert.Equal(await fixture.AuditTime(row.CommandId), row.RecordedAt);
        var latest = (await fixture.ReadHistory(plan.Id, archive.Revision)).Entries[0];
        Assert.Equal((archive.CommandId, archive.Revision, true), (latest.CommandId, latest.Revision, latest.Archived));
        Assert.Equal(await fixture.AuditTime(archive.CommandId), latest.RecordedAt);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ConcurrentProjectCompletionAndFirstLinkedHoldHaveOneWinner()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional track");
        var source = await fixture.Receive(item, 1);
        var plan = Plan(Line(item, 1)) with { Workflow = new("planned", "resale") };
        var project = await fixture.Save(plan);
        var active = Edit(plan, project.Revision) with { Workflow = new("in-progress", "resale") };
        var started = await fixture.Save(active);
        var completion = Edit(active, started.Revision) with { Workflow = new("completed", "resale") };
        var hold = Hold(source, active.Name, 1, source.Placement.Revision, new(plan.Id, started.Revision));

        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<Receipt?> Attempt(Func<Task<Receipt>> action)
        {
            await start.Task;
            try { return await action(); }
            catch (Fault error) when (error.Status == 409) { return null; }
        }
        var finish = Attempt(() => fixture.Save(completion));
        var reserve = Attempt(() => fixture.Save(hold));
        start.SetResult();
        var results = await Task.WhenAll(finish, reserve);
        Assert.NotEqual(results[0] is null, results[1] is null);
        var completed = results[0] is not null;
        var current = await fixture.ReadProject(plan.Id);
        Assert.Equal(completed ? completion.Workflow : active.Workflow, current.Workflow);
        Assert.Equal(completed ? started.Revision + 1 : started.Revision, current.Revision);
        var stock = await fixture.PositionHolds(source);
        Assert.Equal(1, stock.LedgerQuantity);
        Assert.Equal(completed ? 0 : 1, stock.ReservedQuantity);
        Assert.Equal(source.Placement.Revision + (completed ? 0 : 1), stock.PurchaseRevision);
    }
}
