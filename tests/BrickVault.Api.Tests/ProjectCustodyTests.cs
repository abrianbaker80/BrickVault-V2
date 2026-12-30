using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task CheckoutAndInspectedPartialReturnPreserveReceiptIdentityAndProjectCoverage()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var custody = new ProjectCustody(db);
        var item = await fixture.Catalog("Fictional checked-out plate");
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 600m, 6);
        var source = Assert.Single(bins);
        var tray = await CustodyBin(db);
        var plan = Plan(Line(item, 4)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(source, plan.Name, 4, source.Placement.Revision, new(plan.Id, project.Revision)));

        var checkout = CheckoutCommand(project, source, held, tray, 3);
        var correlation = Guid.NewGuid();
        var moved = await custody.Save(checkout, correlation, token);
        Assert.Equal((checkout.CommandId, correlation, "project-checkout", held.Revision + 3),
            (moved.CommandId, moved.CorrelationId, moved.Kind, moved.Revision));
        var evidence = await custody.Get(plan.Id, checkout.CommandId, token);
        Assert.Equal(checkout, evidence.Command);
        Assert.Equal(moved, evidence.Receipt);
        Assert.True(evidence.OccurredAt > DateTime.UnixEpoch);
        Assert.NotNull(evidence.ReplacementHoldId);
        var trayHoldId = evidence.ReplacementHoldId.Value;
        var releases = await new BuildHolds(db).Releases(source.LocationId, source.Placement.EntityId, held.EntityId, null, 25, token);
        var released = Assert.Single(releases.Releases);
        Assert.Equal((evidence.ReleaseId, 3), (released.Id, released.Quantity));

        var line = await fixture.ReadLine(plan.Id, item.EntityId);
        var inTray = Assert.Single(line.Holds, h => h.HoldId == trayHoldId);
        var onShelf = Assert.Single(line.Holds, h => h.HoldId == held.EntityId);
        Assert.True(inTray.CheckedOut);
        Assert.True(inTray.Credited);
        Assert.False(onShelf.CheckedOut);
        Assert.Equal((moved.EntityId, tray.Id, 3, moved.Revision),
            (inTray.PositionId, inTray.LocationId, inTray.RemainingQuantity, inTray.PurchaseRevision));
        Assert.Equal((source.Placement.EntityId, 1, moved.Revision),
            (onShelf.PositionId, onShelf.RemainingQuantity, onShelf.PurchaseRevision));
        Assert.Equal((2L, 0), (line.AvailableQuantity, line.MissingQuantity));
        var materials = new BuildProjects(db);
        var beforeReturn = Assert.Single((await materials.MaterialCosts(plan.Id, project.Revision, token)).Receipts);
        Assert.Equal((delivery.EntityId, 4, "400"), (beforeReturn.DeliveryId, beforeReturn.Quantity, beforeReturn.ItemCostMinor));
        Assert.Equal(moved, await custody.Save(checkout, Guid.NewGuid(), token));
        await Conflict(() => custody.Save(checkout with { Quantity = 2 }, Guid.NewGuid(), token));

        var trayPosition = new Position(source.PurchaseId, tray.Id, tray.Code, moved);
        var direct = Release(trayPosition, moved with { EntityId = trayHoldId }, moved.Revision, 1);
        await Conflict(() => fixture.Save(direct));
        var giveBack = checkout with
        {
            CommandId = Guid.NewGuid(), Action = "return", Inspected = true, ExpectedRevision = moved.Revision,
            HoldId = trayHoldId, SourcePlacementId = moved.EntityId, SourceLocationId = tray.Id, ConfirmedSourceLocationCode = tray.Code,
            DestinationLocationId = source.LocationId, ConfirmedDestinationLocationCode = source.Code, Quantity = 2
        };
        await Assert.ThrowsAsync<Fault>(() => custody.Save(giveBack with { Inspected = false }, Guid.NewGuid(), token));
        var returned = await custody.Save(giveBack, Guid.NewGuid(), token);
        Assert.Equal(("project-return", moved.Revision + 2), (returned.Kind, returned.Revision));
        var returnEvidence = await custody.Get(plan.Id, giveBack.CommandId, token);
        Assert.Equal((giveBack, returned), (returnEvidence.Command, returnEvidence.Receipt));
        Assert.Null(returnEvidence.ReplacementHoldId);
        var returnReleases = await new BuildHolds(db).Releases(tray.Id, moved.EntityId, trayHoldId, null, 25, token);
        Assert.Equal(returnEvidence.ReleaseId, Assert.Single(returnReleases.Releases).Id);
        Assert.Equal(returned, await custody.Save(giveBack, Guid.NewGuid(), token));
        Assert.Equal(moved, await custody.Save(checkout, Guid.NewGuid(), token));

        var after = await fixture.ReadLine(plan.Id, item.EntityId);
        Assert.Equal((4L, 0), (after.AvailableQuantity, after.MissingQuantity));
        Assert.Equal(1, Assert.Single(after.Holds, h => h.CheckedOut is true).RemainingQuantity);
        Assert.Equal(1, Assert.Single(after.Holds, h => h.CheckedOut is false).RemainingQuantity);
        var returnedPosition = Assert.Single(after.Positions, p => p.PositionId == returned.EntityId);
        Assert.Equal((source.LocationId, source.PurchaseId, 2L),
            (returnedPosition.LocationId, returnedPosition.PurchaseId, returnedPosition.AvailableQuantity));
        var trayStock = await fixture.PositionHolds(trayPosition);
        Assert.Equal((returned.Revision, 1, 1), (trayStock.PurchaseRevision, trayStock.LedgerQuantity, trayStock.ReservedQuantity));
        var afterReturn = Assert.Single((await materials.MaterialCosts(plan.Id, project.Revision, token)).Receipts);
        Assert.Equal((delivery.EntityId, 2, "200"), (afterReturn.DeliveryId, afterReturn.Quantity, afterReturn.ItemCostMinor));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task InvalidCustodyDestinationOrProjectRollsBackTheOriginalReleaseAndPurchaseRevision()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var custody = new ProjectCustody(db);
        var item = await fixture.Catalog("Fictional held wheel");
        var source = await fixture.Receive(item, 1);
        var tray = await CustodyBin(db);
        var plan = Plan(Line(item, 1)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var sameName = await fixture.Save(plan with { Id = Guid.NewGuid(), CommandId = Guid.NewGuid() });
        var held = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
        var checkout = CheckoutCommand(project, source, held, tray, 1);
        var newer = await fixture.Save(Edit(plan, project.Revision) with { Priority = 9 });
        await Conflict(() => custody.Save(checkout, Guid.NewGuid(), token));
        await Conflict(() => custody.Save(checkout with { ProjectId = sameName.EntityId }, Guid.NewGuid(), token));
        var current = checkout with { ProjectRevision = newer.Revision };
        await Conflict(() => custody.Save(current with { ConfirmedDestinationLocationCode = source.Code }, Guid.NewGuid(), token));
        var absence = await Assert.ThrowsAsync<Fault>(() => custody.Get(plan.Id, checkout.CommandId, token));
        Assert.Equal(404, absence.Status);

        var stock = await fixture.PositionHolds(source);
        Assert.Equal((held.Revision, 1, 1), (stock.PurchaseRevision, stock.LedgerQuantity, stock.ReservedQuantity));
        Assert.Equal(held.EntityId, Assert.Single(stock.Holds).Id);
        Assert.Empty((await new BuildHolds(db).Releases(source.LocationId, source.Placement.EntityId, held.EntityId, null, 25, token)).Releases);
        var saved = await custody.Save(current, Guid.NewGuid(), token);
        Assert.Equal(held.Revision + 3, saved.Revision);
        var wrongScope = await Assert.ThrowsAsync<Fault>(() => custody.Get(sameName.EntityId, current.CommandId, token));
        Assert.Equal(404, wrongScope.Status);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task CompetingCheckoutsOfOneHoldLeaveOnlyOneTrayAndOneRecoverableReceipt()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var custody = new ProjectCustody(db);
        var item = await fixture.Catalog("Fictional contested axle");
        var source = await fixture.Receive(item, 1);
        var plan = Plan(Line(item, 1)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(source, plan.Name, 1, source.Placement.Revision, new(plan.Id, project.Revision)));
        var first = CheckoutCommand(project, source, held, await CustodyBin(db), 1);
        var second = CheckoutCommand(project, source, held, await CustodyBin(db), 1);
        var start = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        async Task<(ProjectCustodyCommand Command, Receipt? Receipt)> Attempt(ProjectCustodyCommand command)
        {
            await start.Task;
            try { return (command, await custody.Save(command, Guid.NewGuid(), token)); }
            catch (Fault error) when (error.Status == 409) { return (command, null); }
        }
        var pending = Task.WhenAll(Attempt(first), Attempt(second));
        start.SetResult();
        var results = await pending;
        var winner = Assert.Single(results, result => result.Receipt is not null);
        var loser = Assert.Single(results, result => result.Receipt is null);
        var proof = await custody.Get(plan.Id, winner.Command.CommandId, token);
        Assert.Equal(winner.Receipt, proof.Receipt);
        Assert.Equal(held.Revision + 3, proof.Receipt.Revision);
        Assert.Equal(404, (await Assert.ThrowsAsync<Fault>(() => custody.Get(plan.Id, loser.Command.CommandId, token))).Status);
        var line = await fixture.ReadLine(plan.Id, item.EntityId);
        var tray = Assert.Single(line.Holds);
        Assert.True(tray.CheckedOut is true && tray.Credited);
        Assert.Equal(winner.Command.DestinationLocationId, tray.LocationId);
        Assert.Equal(proof.Receipt.EntityId, tray.PositionId);
        Assert.Equal(proof.ReplacementHoldId, tray.HoldId);
        Assert.Equal((0L, 0, 1), (line.AvailableQuantity, line.MissingQuantity, tray.RemainingQuantity));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AdjustmentReviewReturnsOnlyTheExactCheckedOutPositionAndCurrentProjectRevision()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional part for two shortage reviews");
        var shelf = await fixture.Receive(item, 4);
        var destination = await CustodyBin(db);
        var plan = Plan(Line(item, 4)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(shelf, plan.Name, 4, shelf.Placement.Revision, new(plan.Id, project.Revision)));
        var custody = new ProjectCustody(db);
        var move = await custody.Save(CheckoutCommand(project, shelf, held, destination, 3), Guid.NewGuid(), token);
        var evidence = await custody.Get(plan.Id, move.CommandId, token);
        var tray = new Position(shelf.PurchaseId, destination.Id, destination.Code, move);
        var trayCount = await fixture.Count(tray, move.Revision, 2);
        var shelfCount = await fixture.Count(shelf, trayCount.Revision, 0);
        var rename = Edit(plan, project.Revision) with { Name = "Renamed fictional project" };
        var renamed = await fixture.Save(rename);
        var reviews = new StockAdjustmentReviews(db);

        var retained = await reviews.Read(tray.LocationId, move.EntityId, trayCount.EntityId, null, 25, token);
        Assert.Null(retained.ProjectCustody);
        Assert.False(System.Text.Json.JsonSerializer.SerializeToElement(retained, Wire.Json).TryGetProperty("projectCustody", out _));

        var other = await reviews.Read(shelf.LocationId, shelf.Placement.EntityId, shelfCount.EntityId, null, 25, token, projectCustody: true);
        Assert.Equal(1, other.ProtectedProjectQuantity);
        Assert.Null(other.ProjectCustody);

        var reviewed = await reviews.Read(tray.LocationId, move.EntityId, trayCount.EntityId, null, 25, token, projectCustody: true);
        Assert.Equal(shelfCount.Revision, reviewed.PurchaseRevision);
        Assert.NotNull(evidence.ReplacementHoldId);
        Assert.Equal(new AdjustmentProjectCustody(evidence.ReplacementHoldId.Value, plan.Id, renamed.Revision, rename.Name, 3),
            reviewed.ProjectCustody);
    }

    private static ProjectCustodyCommand CheckoutCommand(Receipt project, Position source, Receipt held, (Guid Id, string Code) tray, int quantity) => new()
    {
        CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, ExpectedRevision = held.Revision,
        ProjectId = project.EntityId, ProjectRevision = project.Revision, HoldId = held.EntityId,
        SourcePlacementId = source.Placement.EntityId, SourceLocationId = source.LocationId, ConfirmedSourceLocationCode = source.Code,
        DestinationLocationId = tray.Id, ConfirmedDestinationLocationCode = tray.Code, Quantity = quantity, Action = "checkout", Inspected = false
    };

    private static async Task<(Guid Id, string Code)> CustodyBin(NpgsqlDataSource db)
    {
        var code = "TRAY-" + Guid.NewGuid().ToString("N")[..12].ToUpperInvariant();
        var location = await new References(db).Save(new LocationCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional project tray"
        }, Guid.NewGuid(), TestContext.Current.CancellationToken);
        return (location.EntityId, code);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task QuarantineAfterCatalogChangeReplacesOnlyTheInspectedQuantityOfTheTrayHold()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var identity = Fixture.NewCatalog("Fictional panel awaiting a tray inspection");
        var item = await fixture.Save(identity);
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 300m, 3);
        var (project, tray, holdId) = await CheckoutForException(fixture, db, item, Assert.Single(bins), 3);
        var changed = await fixture.Save(identity with
        {
            CommandId = Guid.NewGuid(), Id = item.EntityId, ExpectedRevision = item.Revision,
            Name = "Fictional revised panel description"
        });
        var before = Assert.Single((await fixture.ReadLine(project.EntityId, item.EntityId)).Holds);
        Assert.True(before.CheckedOut);
        Assert.False(before.Credited);

        var quarantines = new StockQuarantines(db);
        var request = new StockQuarantineCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = tray.PurchaseId, ExpectedRevision = tray.Placement.Revision,
            PositionId = tray.Placement.EntityId, LocationId = tray.LocationId, ConfirmedLocationCode = tray.Code,
            CatalogId = item.EntityId, CatalogRevision = changed.Revision, Quantity = 1,
            Reason = "One inspected panel is damaged", ProjectRelease = new(holdId, project.EntityId, project.Revision, 1)
        };
        await Conflict(() => quarantines.Save(request with { CatalogRevision = item.Revision }, Guid.NewGuid(), token));
        await Assert.ThrowsAsync<Fault>(() => quarantines.Save(request with
        {
            ProjectRelease = new(holdId, project.EntityId, project.Revision, 2)
        }, Guid.NewGuid(), token));
        var unmodified = await quarantines.Snapshot(tray.Placement.EntityId, null, 25, token);
        Assert.Equal((tray.Placement.Revision, 3, 3, 0),
            (unmodified.PurchaseRevision, unmodified.OnHandQuantity, unmodified.HeldQuantity, unmodified.QuarantinedQuantity));
        var holds = new BuildHolds(db);
        async Task<StockHoldReleasePage> Releases() =>
            await holds.Releases(tray.LocationId, tray.Placement.EntityId, holdId, null, 25, token);
        Assert.Empty((await Releases()).Releases);

        var receipt = await quarantines.Save(request, Guid.NewGuid(), token);
        Assert.Equal(("quarantine", tray.Placement.Revision + 2), (receipt.Kind, receipt.Revision));
        Assert.Equal(receipt, await quarantines.Save(request, Guid.NewGuid(), token));
        var mismatch = await Assert.ThrowsAsync<Fault>(() => quarantines.Save(request with { ProjectRelease = null }, Guid.NewGuid(), token));
        Assert.Equal("command_mismatch", mismatch.Code);
        var recorded = await quarantines.Evidence(tray.Placement.EntityId, receipt.EntityId, null, token);
        Assert.Equal((delivery.EntityId, changed.Revision, item.EntityId, 1, receipt.CommandId),
            (recorded.DeliveryId, recorded.CatalogRevision, recorded.CatalogId, recorded.Quantity, recorded.CommandId));
        var after = await quarantines.Snapshot(tray.Placement.EntityId, null, 25, token);
        Assert.Equal((receipt.Revision, 3, 2, 1, 0),
            (after.PurchaseRevision, after.OnHandQuantity, after.HeldQuantity, after.QuarantinedQuantity, after.SellableQuantity));
        var remaining = Assert.Single((await fixture.ReadLine(project.EntityId, item.EntityId)).Holds);
        Assert.True(remaining.CheckedOut);
        Assert.False(remaining.Credited);
        Assert.Equal((holdId, 2), (remaining.HoldId, remaining.RemainingQuantity));
        var release = Assert.Single((await Releases()).Releases);
        Assert.Equal((1, tray.Placement.Revision), (release.Quantity, release.ExpectedPurchaseRevision));
        await AssertCustodyException(db, project, release.Id, null, receipt.EntityId);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task WitnessedLossOfOneCheckedOutUnitPreservesTwoHeldUnitsAndTheReceiptCost()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional axle counted in a build tray");
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 1.1m, 3);
        var source = Assert.Single(bins);
        var (project, tray, holdId) = await CheckoutForException(fixture, db, item, source, 3);
        var first = await fixture.Count(tray, tray.Placement.Revision, 2);
        var latest = await fixture.Count(tray, first.Revision, 2);
        var losses = new StockLosses(db);
        var command = new StockLossCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = tray.PurchaseId, ExpectedRevision = latest.Revision,
            PositionId = tray.Placement.EntityId, LocationId = tray.LocationId, ConfirmedLocationCode = tray.Code,
            CaseId = first.EntityId, ExpectedObservationId = latest.EntityId, OfferReductions = [],
            Reason = "Two independent counts found two of three checked-out axles",
            ProjectRelease = new(holdId, project.EntityId, project.Revision, 1)
        };

        await Conflict(() => losses.Save(command with { ExpectedObservationId = first.EntityId }, Guid.NewGuid(), token));
        await Assert.ThrowsAsync<Fault>(() => losses.Save(command with
        {
            ProjectRelease = new(holdId, project.EntityId, project.Revision, 2)
        }, Guid.NewGuid(), token));
        var before = await fixture.PositionHolds(tray);
        Assert.Equal((latest.Revision, 3, 3), (before.PurchaseRevision, before.LedgerQuantity, before.ReservedQuantity));
        Assert.Equal(first.EntityId, before.ShortageId);
        var holds = new BuildHolds(db);
        async Task<StockHoldReleasePage> Releases() =>
            await holds.Releases(tray.LocationId, tray.Placement.EntityId, holdId, null, 25, token);
        Assert.Empty((await Releases()).Releases);

        var receipt = await losses.Save(command, Guid.NewGuid(), token);
        Assert.Equal(("stock-loss", latest.Revision + 2), (receipt.Kind, receipt.Revision));
        Assert.Equal(receipt, await losses.Save(command, Guid.NewGuid(), token));
        var evidence = await losses.Read(tray.LocationId, tray.Placement.EntityId, null, null, receipt.EntityId, null, null, 25, token);
        Assert.Equal((receipt.CommandId, first.EntityId, latest.EntityId, delivery.EntityId, source.Placement.EntityId),
            (evidence.CommandId, evidence.CaseId, evidence.ReviewedObservation.Id, evidence.Receipt.DeliveryId, evidence.Receipt.OriginPlacementId));
        Assert.Equal((3, 2, 1, 2), (evidence.LedgerQuantityBefore, evidence.LedgerQuantityAfter, evidence.LostQuantity, evidence.ProtectedProjectQuantity));
        Assert.Equal(0.3m, evidence.AllocatedItemCostMinor);
        Assert.Equal(0.8m, evidence.RemainingDeliveryItemCostMinor);
        var release = Assert.Single((await Releases()).Releases);
        Assert.Equal((1, first.EntityId, latest.EntityId), (release.Quantity, release.ShortageId, release.ExpectedObservationId));
        await AssertCustodyException(db, project, release.Id, receipt.EntityId, null);
        var stock = await fixture.PositionHolds(tray);
        Assert.Null(stock.ShortageId);
        Assert.Equal((receipt.Revision, 2, 2), (stock.PurchaseRevision, stock.LedgerQuantity, stock.ReservedQuantity));
        var line = await fixture.ReadLine(project.EntityId, item.EntityId);
        var remaining = Assert.Single(line.Holds);
        Assert.True(remaining.CheckedOut is true && remaining.Credited);
        Assert.Equal((holdId, 2, 0L, 1), (remaining.HoldId, remaining.RemainingQuantity, line.AvailableQuantity, line.MissingQuantity));
    }

    private static async Task<(Receipt Project, Position Tray, Guid HoldId)> CheckoutForException(
        Fixture fixture, NpgsqlDataSource db, Receipt item, Position source, int quantity)
    {
        var token = TestContext.Current.CancellationToken;
        var plan = Plan(Line(item, quantity)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(source, plan.Name, quantity, source.Placement.Revision, new(plan.Id, project.Revision)));
        var destination = await CustodyBin(db);
        var command = CheckoutCommand(project, source, held, destination, quantity);
        var custody = new ProjectCustody(db);
        var moved = await custody.Save(command, Guid.NewGuid(), token);
        var checkout = await custody.Get(plan.Id, moved.CommandId, token);
        Assert.NotNull(checkout.ReplacementHoldId);
        return (project, new Position(source.PurchaseId, destination.Id, destination.Code, moved), checkout.ReplacementHoldId.Value);
    }

    private static async Task AssertCustodyException(NpgsqlDataSource db, Receipt project, Guid releaseId, Guid? lossId, Guid? quarantineId)
    {
        var token = TestContext.Current.CancellationToken;
        await using var connection = await db.OpenConnectionAsync(token);
        var proof = Assert.Single(await Database.Rows(connection, null, """
            SELECT project_id,project_revision,loss_id,quarantine_id FROM brickvault.project_custody_exceptions WHERE release_id=$1
            """, row => (row.GetGuid(0), row.GetInt32(1), Database.Optional<Guid>(row, 2), Database.Optional<Guid>(row, 3)), token, releaseId));
        Assert.Equal((project.EntityId, project.Revision, lossId, quarantineId), proof);
    }
}
