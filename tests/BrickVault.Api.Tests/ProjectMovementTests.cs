using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ProjectMovementsPageWithinOneRevisionAndRetainTheOriginalLotAfterRenameAndArchive()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var custody = new ProjectCustody(db);
        var catalog = Fixture.NewCatalog("Fictional movement-history gear");
        var item = await fixture.Save(catalog);
        const int pieces = 26;
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 260m, pieces);
        var shelf = Assert.Single(bins);
        var tray = await CustodyBin(db);
        var plan = Plan(Line(item, pieces)) with { Workflow = new("in-progress", "personal") };
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(shelf, plan.Name, pieces, shelf.Placement.Revision, new(plan.Id, project.Revision)));
        var originalLine = await fixture.ReadLine(plan.Id, item.EntityId);
        var sourceHold = Assert.Single(originalLine.Holds);
        var checkout = CheckoutCommand(project, shelf, held, tray, pieces);
        var moved = await custody.Save(checkout, Guid.NewGuid(), token);
        var checkoutEvidence = await custody.Get(plan.Id, moved.CommandId, token);
        Assert.NotNull(checkoutEvidence.ReplacementHoldId);
        var returnCommand = checkout with
        {
            Action = "return", Inspected = true, Quantity = 1, HoldId = checkoutEvidence.ReplacementHoldId.Value,
            SourcePlacementId = moved.EntityId, SourceLocationId = tray.Id, ConfirmedSourceLocationCode = tray.Code,
            DestinationLocationId = shelf.LocationId, ConfirmedDestinationLocationCode = shelf.Code
        };

        var receipts = new List<Receipt> { moved };
        for (var i = 0; i < pieces - 1; i++)
            receipts.Add(await custody.Save(returnCommand with
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = receipts[^1].Revision
            }, Guid.NewGuid(), token));

        var first = await projects.Movements(plan.Id, project.Revision, null, token);
        Assert.Equal((plan.Id, project.Revision), (first.ProjectId, first.ThroughRevision));
        Assert.Equal(receipts.Skip(1).Reverse().Select(r => r.CommandId), first.Entries.Select(row => row.CommandId));
        Assert.Equal(first.Entries[^1].CommandId, first.NextBefore);
        Assert.All(first.Entries, row => Assert.Equal(project.Revision, row.ProjectRevision));

        var rename = Edit(plan, project.Revision) with { Name = "Renamed fictional gear assembly" };
        var renamed = await fixture.Save(rename);
        var lastReturn = await custody.Save(returnCommand with
        {
            CommandId = Guid.NewGuid(), ProjectRevision = renamed.Revision, ExpectedRevision = receipts[^1].Revision
        }, Guid.NewGuid(), token);
        var archived = await fixture.Save(Edit(rename, renamed.Revision) with { Archived = true });
        await fixture.Save(catalog with
        {
            CommandId = Guid.NewGuid(), Id = item.EntityId, ExpectedRevision = item.Revision,
            Name = "Later description of this fictional gear"
        });
        Assert.Empty((await fixture.ReadLine(plan.Id, item.EntityId)).Holds);

        var older = await projects.Movements(plan.Id, project.Revision, first.NextBefore, token);
        var originalCheckout = Assert.Single(older.Entries);
        Assert.Null(older.NextBefore);
        Assert.Equal((moved.CommandId, moved.CorrelationId, moved.CommandId, moved.EntityId),
            (originalCheckout.CommandId, originalCheckout.CorrelationId, originalCheckout.CheckoutCommandId, originalCheckout.ReceiptId));
        Assert.Equal(("project-checkout", project.Revision, plan.Name, pieces),
            (originalCheckout.Kind, originalCheckout.ProjectRevision, originalCheckout.ProjectName, originalCheckout.Quantity));
        Assert.Equal((held.EntityId, shelf.Placement.EntityId, shelf.LocationId, shelf.Code),
            (originalCheckout.HoldId, originalCheckout.PositionId, originalCheckout.LocationId, originalCheckout.SourceCode));
        Assert.Equal(tray.Id, originalCheckout.DestinationId);
        Assert.Equal(tray.Code, originalCheckout.DestinationCode);
        Assert.Equal(checkoutEvidence.OccurredAt, originalCheckout.RecordedAt);
        var sameBound = await projects.Movements(plan.Id, project.Revision, null, token);
        Assert.Equal(first.Entries.ToArray(), sameBound.Entries.ToArray());
        var wrongBound = await Assert.ThrowsAsync<Fault>(() => projects.Movements(plan.Id, project.Revision, lastReturn.CommandId, token));
        Assert.InRange(wrongBound.Status, 400, 499);

        var newest = await projects.Movements(plan.Id, archived.Revision, null, token);
        Assert.Equal(newest.Entries[^1].CommandId, newest.NextBefore);
        var rest = await projects.Movements(plan.Id, archived.Revision, newest.NextBefore, token);
        Assert.Null(rest.NextBefore);
        var all = newest.Entries.Concat(rest.Entries).ToArray();
        receipts.Add(lastReturn);
        Assert.Equal(receipts.AsEnumerable().Reverse().Select(r => r.CommandId), all.Select(row => row.CommandId));
        Assert.Equal(rename.Name, all[0].ProjectName);
        Assert.Equal(renamed.Revision, all[0].ProjectRevision);
        Assert.All(all.Skip(1), row => Assert.Equal(plan.Name, row.ProjectName));
        Assert.All(all, row =>
        {
            Assert.Equal(moved.CommandId, row.CheckoutCommandId);
            Assert.Equal(originalLine.Catalog, row.Catalog);
            Assert.Equal((delivery.EntityId, sourceHold.PurchaseReference, sourceHold.DeliveryReference),
                (row.DeliveryId, row.PurchaseReference, row.DeliveryReference));
            Assert.False(string.IsNullOrWhiteSpace(row.Reason));
        });
        var byCommand = receipts.ToDictionary(r => r.CommandId);
        Assert.All(all.SkipLast(1), row =>
        {
            var receipt = byCommand[row.CommandId];
            Assert.Equal(("project-return", 1, receipt.EntityId, receipt.CorrelationId),
                (row.Kind, row.Quantity, row.ReceiptId, row.CorrelationId));
            Assert.Equal((returnCommand.HoldId, moved.EntityId, tray.Id, tray.Code),
                (row.HoldId, row.PositionId, row.LocationId, row.SourceCode));
            Assert.Equal(shelf.LocationId, row.DestinationId);
            Assert.Equal(shelf.Code, row.DestinationCode);
        });
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MovementCursorFromAnotherProjectCannotReadOrHideRowsInTheSelectedProject()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var projects = new BuildProjects(db);
        var item = await fixture.Catalog("Fictional projects sharing a name and item");
        var one = await CheckoutForException(fixture, db, item, await fixture.Receive(item, 1), 1);
        var two = await CheckoutForException(fixture, db, item, await fixture.Receive(item, 1), 1);

        var first = Assert.Single((await projects.Movements(one.Project.EntityId, one.Project.Revision, null, token)).Entries);
        var second = Assert.Single((await projects.Movements(two.Project.EntityId, two.Project.Revision, null, token)).Entries);
        Assert.Equal(first.ProjectName, second.ProjectName);
        Assert.NotEqual(first.CommandId, second.CommandId);
        var foreign = await Assert.ThrowsAsync<Fault>(() =>
            projects.Movements(two.Project.EntityId, two.Project.Revision, first.CommandId, token));
        Assert.InRange(foreign.Status, 400, 499);
        var end = await projects.Movements(two.Project.EntityId, two.Project.Revision, second.CommandId, token);
        Assert.Empty(end.Entries);
        Assert.Null(end.NextBefore);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MixedLossHistoryCountsOnlyTheQuantityReleasedFromCheckout()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional project wheel");
        var source = await fixture.Receive(item, 3);
        var (project, tray, holdId) = await CheckoutForException(fixture, db, item, source, 3);
        var quarantine = await new StockQuarantines(db).Save(new StockQuarantineCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = tray.PurchaseId, ExpectedRevision = tray.Placement.Revision,
            PositionId = tray.Placement.EntityId, LocationId = tray.LocationId, ConfirmedLocationCode = tray.Code,
            CatalogId = item.EntityId, CatalogRevision = item.Revision, Quantity = 1, Reason = "Cracked wheel",
            ProjectRelease = new(holdId, project.EntityId, project.Revision, 1)
        }, Guid.NewGuid(), token);
        var count = await fixture.Count(tray, quarantine.Revision, 1);
        var losses = new StockLosses(db);
        var loss = await losses.Save(new StockLossCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = tray.PurchaseId, ExpectedRevision = count.Revision,
            PositionId = tray.Placement.EntityId, LocationId = tray.LocationId, ConfirmedLocationCode = tray.Code,
            CaseId = count.EntityId, ExpectedObservationId = count.EntityId, OfferReductions = [],
            QuarantineAttributions = [new(quarantine.EntityId, 1)],
            Reason = "One quarantined and one checked-out wheel missing",
            ProjectRelease = new(holdId, project.EntityId, project.Revision, 1)
        }, Guid.NewGuid(), token);
        var history = await new BuildProjects(db).Movements(project.EntityId, project.Revision, null, token);
        Assert.Collection(history.Entries,
            row => Assert.Equal(("stock-loss", loss.EntityId, 1), (row.Kind, row.ReceiptId, row.Quantity)),
            row => Assert.Equal(("quarantine", quarantine.EntityId, 1), (row.Kind, row.ReceiptId, row.Quantity)),
            row => Assert.Equal(("project-checkout", tray.Placement.EntityId, 3), (row.Kind, row.ReceiptId, row.Quantity)));
        Assert.All(history.Entries, row => Assert.Equal(tray.Placement.CommandId, row.CheckoutCommandId));
        var posting = await losses.Read(tray.LocationId, tray.Placement.EntityId, null, null, loss.EntityId, null, null, 25, token,
            quarantine: true);
        Assert.Equal(2, posting.LostQuantity);
        Assert.Equal(1, posting.ProtectedProjectQuantity);
    }
}
