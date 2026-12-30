using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OnlyExactProjectHoldsCreditTheRequirementAndReplayTheOriginalReceipt()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional arches");
        var position = await fixture.Receive(item, 4);
        var request = Plan(Line(item, 7));
        var project = await fixture.Save(request);
        var before = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal((4L, 3), (before.AvailableQuantity, before.MissingQuantity));

        // The displayed purpose matches exactly, but the operator did not tie this hold to a project.
        var manual = await fixture.Save(Hold(position, request.Name, 1, position.Placement.Revision));
        var afterManual = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal((3L, 4), (afterManual.AvailableQuantity, afterManual.MissingQuantity));
        Assert.Empty(afterManual.Holds!);

        var link = new BuildProjectLink(project.EntityId, project.Revision);
        var command = Hold(position, request.Name, 2, manual.Revision, link);
        var saved = await fixture.Save(command);
        Assert.Equal(saved, await fixture.Save(command));
        var mismatch = await Assert.ThrowsAsync<Fault>(() => fixture.Save(command with { Project = null }));
        Assert.Equal((409, "command_mismatch"), (mismatch.Status, mismatch.Code));

        var line = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal((1L, 4), (line.AvailableQuantity, line.MissingQuantity));
        var available = Assert.Single(line.Positions!);
        Assert.Equal(position.Placement.EntityId, available.PositionId);
        Assert.Equal(1L, available.AvailableQuantity);
        var active = Assert.Single(line.Holds!);
        Assert.Equal((saved.EntityId, position.Placement.EntityId, project.Revision, 2, true),
            (active.HoldId, active.PositionId, active.ProjectRevision, active.RemainingQuantity, active.Credited));

        var stock = await fixture.PositionHolds(position);
        Assert.Equal(4, stock.LedgerQuantity);
        Assert.Equal(3, stock.ReservedQuantity);
        Assert.Equal(saved.Revision, stock.PurchaseRevision);
        var savedHold = Assert.Single(stock.Holds, row => row.Id == saved.EntityId);
        Assert.Equal(link, savedHold.Project);
        Assert.Equal(saved.CorrelationId, savedHold.CorrelationId);
        Assert.Null(Assert.Single(stock.Holds, row => row.Id == manual.EntityId).Project);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task InvalidProjectHoldsLeaveBothPurchaseAndRequirementUnchanged()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional selected plate");
        var other = await fixture.Catalog("Fictional unrelated plate");
        var position = await fixture.Receive(item, 5);
        var otherPosition = await fixture.Receive(other, 4);
        var plan = Plan(Line(item, 2));
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(project.EntityId, project.Revision);
        var command = Hold(position, plan.Name, 1, position.Placement.Revision, link);

        foreach (var invalid in new[]
        {
            command with { CommandId = Guid.NewGuid(), Quantity = 3 },
            command with { CommandId = Guid.NewGuid(), Project = new BuildProjectLink(Guid.NewGuid(), 1) },
            command with { CommandId = Guid.NewGuid(), Purpose = "Fictional different project" },
            Hold(otherPosition, plan.Name, 1, otherPosition.Placement.Revision, link)
        })
            await Conflict(() => fixture.Save(invalid));

        var changed = await fixture.Save(Edit(plan, project.Revision) with { Priority = 9 });
        await Conflict(() => fixture.Save(command));
        Assert.Equal(changed.Revision, (await fixture.ReadProject(project.EntityId)).Revision);
        var line = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal((5L, 0), (line.AvailableQuantity, line.MissingQuantity));
        Assert.Empty(line.Holds!);
        foreach (var source in new[] { position, otherPosition })
        {
            var stock = await fixture.PositionHolds(source);
            Assert.Equal(source.Placement.Revision, stock.PurchaseRevision);
            Assert.Empty(stock.Holds);
        }
        var valid = command with { Project = new BuildProjectLink(project.EntityId, changed.Revision) };
        Assert.Equal(position.Placement.Revision + 1, (await fixture.Save(valid)).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task IndependentPurchasesCannotBothReserveTheFinalProjectUnit()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional coupling");
        var first = await fixture.Receive(item, 1);
        var second = await fixture.Receive(item, 1);
        var plan = Plan(Line(item, 1));
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(project.EntityId, project.Revision);
        var stock = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal(2L, stock.AvailableQuantity);
        Assert.Equal(2, stock.Positions!.Count);
        var ready = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<(Position Source, StockHoldCommand Command, Receipt? Receipt)> Reserve(Position source)
        {
            var command = Hold(source, plan.Name, 1, source.Placement.Revision, link);
            await ready.Task;
            try { return (source, command, await fixture.Save(command)); }
            catch (Fault error) when (error.Status == 409) { return (source, command, null); }
        }

        var attempts = Task.WhenAll(Reserve(first), Reserve(second));
        ready.SetResult();
        var results = await attempts;
        var winner = Assert.Single(results, row => row.Receipt is not null);
        var loser = Assert.Single(results, row => row.Receipt is null);
        Assert.Equal(winner.Receipt, await fixture.Save(winner.Command));
        var available = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal((1L, 0), (available.AvailableQuantity, available.MissingQuantity));
        Assert.Equal(loser.Source.Placement.EntityId, Assert.Single(available.Positions!).PositionId);
        Assert.Equal(winner.Receipt!.EntityId, Assert.Single(available.Holds!).HoldId);
        var untouched = await fixture.PositionHolds(loser.Source);
        Assert.Equal(loser.Source.Placement.Revision, untouched.PurchaseRevision);
        Assert.Empty(untouched.Holds);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ReleasesPermitSafeRequirementEditsWithoutDroppingAnyActiveHold()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional gear");
        var other = await fixture.Catalog("Fictional axle");
        var position = await fixture.Receive(item, 5);
        var required = Line(item, 3);
        var otherLine = Line(other, 1);
        var plan = Plan(required, otherLine);
        var project = await fixture.Save(plan);
        var command = Hold(position, plan.Name, 3, position.Placement.Revision,
            new BuildProjectLink(project.EntityId, project.Revision));
        var linked = await fixture.Save(command);

        async Task VerifyProtected(BuildProjectCommand edit)
        {
            await Conflict(() => fixture.Save(edit with { Archived = true }));
            await Conflict(() => fixture.Save(edit with { Lines = [required with { Quantity = 1 }, otherLine] }));
            await Conflict(() => fixture.Save(edit with { Lines = [otherLine] }));
            Assert.Equal(edit.ExpectedRevision, (await fixture.ReadProject(project.EntityId)).Revision);
        }

        var pendingEdit = Edit(plan, project.Revision);
        await VerifyProtected(pendingEdit);
        var updated = pendingEdit with { Priority = 10 };
        var priority = await fixture.Save(updated);
        Assert.Equal(2, priority.Revision);
        Assert.Equal(10, (await fixture.ReadProject(project.EntityId)).Priority);
        var retained = Assert.Single((await fixture.ReadLine(project.EntityId, item.EntityId)).Holds!);
        Assert.Equal(linked.EntityId, retained.HoldId);
        Assert.Equal(project.Revision, retained.ProjectRevision);
        Assert.True(retained.Credited);

        var partial = await fixture.Save(Release(position, linked, linked.Revision, 1));
        var partiallyReleased = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal(3L, partiallyReleased.AvailableQuantity);
        Assert.Equal(2, Assert.Single(partiallyReleased.Holds!).RemainingQuantity);
        var reduce = Edit(updated, priority.Revision);
        await VerifyProtected(reduce);
        var lowered = await fixture.Save(reduce with { Lines = [required with { Quantity = 2 }, otherLine] });
        Assert.Equal(3, lowered.Revision);

        await fixture.Save(Release(position, linked, partial.Revision, 2));
        var released = await fixture.ReadLine(project.EntityId, item.EntityId);
        Assert.Equal(5L, released.AvailableQuantity);
        Assert.Empty(released.Holds!);
        var removed = Edit(updated, lowered.Revision) with { Lines = [otherLine] };
        var removal = await fixture.Save(removed);
        Assert.Equal(other.EntityId, Assert.Single((await fixture.ReadProject(project.EntityId)).Lines).Catalog.Id);
        var archived = await fixture.Save(Edit(removed, removal.Revision) with { Archived = true });
        Assert.True((await fixture.ReadProject(project.EntityId)).Archived);
        Assert.Equal(5, archived.Revision);
        Assert.Equal(linked, await fixture.Save(command));
        Assert.Empty((await fixture.ReadLine(project.EntityId, other.EntityId)).Holds);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AShortageSuspendsCoverageWithoutReleasingTheChosenHold()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional tile");
        var source = await fixture.Receive(item, 5);
        var plan = Plan(Line(item, 4));
        var project = await fixture.Save(plan);
        var linked = Hold(source, plan.Name, 4, source.Placement.Revision, new(project.EntityId, project.Revision));
        var saved = await fixture.Save(linked);
        await fixture.Count(source, saved.Revision, 2);
        var line = await fixture.ReadLine(plan.Id, item.EntityId);
        var hold = Assert.Single(line.Holds);
        Assert.Equal((saved.EntityId, 4, false), (hold.HoldId, hold.RemainingQuantity, hold.Credited));
        Assert.Equal((0L, 4), (line.AvailableQuantity, line.MissingQuantity));
        var actual = await fixture.PositionHolds(source);
        Assert.NotNull(actual.ShortageId);
        Assert.Equal((5, 4), (actual.LedgerQuantity, actual.ReservedQuantity));
        await Conflict(() => fixture.Save(Release(source, saved, actual.PurchaseRevision, 1)));
        Assert.Equal(saved, await fixture.Save(linked));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AProjectArchiveAndTheFirstHoldCannotBothCommit()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Fictional canopy");
        var source = await fixture.Receive(item, 2);
        var plan = Plan(Line(item, 2));
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(project.EntityId, project.Revision);
        var reserve = Hold(source, plan.Name, 1, source.Placement.Revision, link);
        var archive = Edit(plan, project.Revision) with { Archived = true };
        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<bool> Attempt(Func<Task<Receipt>> action)
        {
            await start.Task;
            try { await action(); return true; }
            catch (Fault error) when (error.Status == 409) { return false; }
        }
        var outcomes = Task.WhenAll(Attempt(() => fixture.Save(archive)), Attempt(() => fixture.Save(reserve)));
        start.SetResult();
        var result = await outcomes;
        Assert.NotEqual(result[0], result[1]);
        var current = await fixture.ReadProject(project.EntityId);
        Assert.Equal(result[0], current.Archived);
        Assert.Equal(result[1] ? 1 : 0, Assert.Single(current.Lines).Holds.Count);
        Assert.Equal(result[1] ? 1 : 0, (await fixture.PositionHolds(source)).ReservedQuantity);
    }

    private static BuildProjectLineInput Line(Receipt item, int quantity) => new(item.EntityId, item.Revision, quantity);

    private static BuildProjectCommand Plan(params BuildProjectLineInput[] lines) => new()
    {
        CommandId = Guid.NewGuid(), Id = Guid.NewGuid(), ExpectedRevision = 0, Name = "Fictional hold project",
        Priority = 5, Notes = "Fictional test requirements", Archived = false, Lines = lines
    };

    private static BuildProjectCommand Edit(BuildProjectCommand plan, int revision) =>
        plan with { CommandId = Guid.NewGuid(), ExpectedRevision = revision };

    private static StockHoldCommand Hold(Position source, string purpose, int quantity, int revision, BuildProjectLink? project = null) => new()
    {
        CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, PositionId = source.Placement.EntityId,
        LocationId = source.LocationId, ConfirmedLocationCode = source.Code, ExpectedRevision = revision,
        Quantity = quantity, Purpose = purpose, Reason = "Fictional counted stock for a model", Project = project
    };

    private static StockHoldReleaseCommand Release(Position source, Receipt held, int revision, int quantity) => new()
    {
        CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, HoldId = held.EntityId, ExpectedRevision = revision,
        Quantity = quantity, Reason = "Fictional held stock returned to free inventory"
    };

    private static async Task Conflict(Func<Task> action) => Assert.Equal(409, (await Assert.ThrowsAsync<Fault>(action)).Status);

    private sealed record Position(Guid PurchaseId, Guid LocationId, string Code, Receipt Placement);

    private sealed class Fixture(NpgsqlDataSource db, CancellationToken token) : IAsyncDisposable
    {
        private readonly References references = new(db);
        private readonly Receiving receiving = new(db);
        private readonly BuildProjects projects = new(db);
        private readonly BuildHolds holds = new(db);

        public static Fixture Create()
        {
            var connection = Environment.GetEnvironmentVariable("BV_TEST_PROJECTS_DB");
            Assert.SkipWhen(string.IsNullOrEmpty(connection), "BV_TEST_PROJECTS_DB with the dedicated project test database is required.");
            var settings = new NpgsqlConnectionStringBuilder(connection);
            Assert.True(settings.Host is "127.0.0.1" or "::1" && settings.Username == "bv_api" &&
                settings.Database == "bv_m2_test_projects");
            return new Fixture(NpgsqlDataSource.Create(settings.ConnectionString), TestContext.Current.CancellationToken);
        }

        public Task<Receipt> Catalog(string name) => Save(NewCatalog(name));

        public Task<Receipt> Save(CatalogCommand command) => references.Save(command, Guid.NewGuid(), token);

        public static CatalogCommand NewCatalog(string name) => new()
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, ItemType = "part", ItemNumber = Guid.NewGuid().ToString("N"),
            Variant = null, Name = name, ColorId = 0, ColorState = "known", Condition = "new", Completeness = "complete",
            Source = "Fictional project hold catalog", License = "operator-owned", Mapping = "confirmed"
        };

        public async Task<Position> Receive(Receipt item, int quantity)
        {
            var code = "PH-" + Guid.NewGuid().ToString("N")[..12].ToUpperInvariant();
            var bin = await references.Save(new LocationCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional project stock bin"
            }, Guid.NewGuid(), token);
            var purchase = await receiving.Save(new PurchaseCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = code, Source = "Fictional project invoice",
                Currency = "USD", OrderedQuantity = quantity, PendingChargeMinor = null
            }, Guid.NewGuid(), token);
            var delivery = await receiving.Save(new DeliveryCommand
            {
                CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = purchase.Revision,
                Reference = "Fictional hold supply", CatalogId = item.EntityId, Quantity = quantity, ItemCostMinor = 100
            }, Guid.NewGuid(), token);
            var placement = await receiving.Save(new PutawayCommand
            {
                CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = delivery.Revision,
                DeliveryId = delivery.EntityId, CatalogId = item.EntityId, LocationId = bin.EntityId,
                ConfirmedLocationCode = code, Quantity = quantity
            }, Guid.NewGuid(), token);
            return new(purchase.EntityId, bin.EntityId, code, placement);
        }

        public Task<Receipt> Count(Position source, int revision, int quantity) => new StockCounts(db).Save(new StockCountCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, ExpectedRevision = revision,
            PositionId = source.Placement.EntityId, LocationId = source.LocationId, ConfirmedLocationCode = source.Code,
            CountedQuantity = quantity, Reason = "Fictional shortage in a bin with held stock"
        }, Guid.NewGuid(), token);

        public Task<Receipt> Save(BuildProjectCommand command) => projects.Save(command, Guid.NewGuid(), token);
        public Task<Receipt> Save(BuildHoldCommand command) => holds.Save(command, Guid.NewGuid(), token);

        public Task<ProjectColorPage> ReadColors(Guid id, int through, int? before = null) =>
            projects.ColorChanges(id, through, before, token);

        public Task<ProjectHistoryPage> ReadHistory(Guid id, int through, int? before = null) =>
            projects.History(id, through, before, token);

        public async Task<DateTime> AuditTime(Guid commandId)
        {
            await using var connection = await db.OpenConnectionAsync(token);
            return Assert.Single(await Database.Rows(connection, null,
                "SELECT occurred_at FROM brickvault.audit WHERE command_id=$1",
                row => row.GetDateTime(0), token, commandId));
        }

        public async Task<BuildProjectRow> ReadProject(Guid id) =>
            Assert.Single((await projects.Snapshot(token)).Projects, project => project.Id == id);

        public async Task<BuildProjectLine> ReadLine(Guid projectId, Guid catalogId) =>
            Assert.Single((await ReadProject(projectId)).Lines, line => line.Catalog.Id == catalogId);

        public Task<StockHoldPositionSnapshot> PositionHolds(Position position) =>
            holds.Snapshot(position.LocationId, position.Placement.EntityId, null, 25, token);

        public ValueTask DisposeAsync() => db.DisposeAsync();
    }
}
