using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private sealed record MovableBuild(ProjectUseCommand Posting, Receipt Delivery, Receipt Part, (Guid Id, string Code) Bin);

    private static async Task<MovableBuild> AssembleForTransfer(Fixture fixture, NpgsqlDataSource db, CancellationToken token)
    {
        var part = await fixture.Catalog("Fictional bracket");
        var identity = Fixture.NewCatalog("Fictional finished station") with
            { ItemType = "set", Condition = "used", ColorId = null, ColorState = "not-applicable" };
        var set = await fixture.Save(identity);
        var (delivery, bins) = await ReceiveCostLayer(db, part, "USD", 1.1m, 3);
        var source = Assert.Single(bins);
        var plan = Plan(Line(part, 2)) with { Workflow = new("in-progress", "resale") };
        var project = await fixture.Save(plan);
        var bin = await CustodyBin(db);
        var held = await fixture.Save(Hold(source, plan.Name, 2, source.Placement.Revision, new(plan.Id, project.Revision)));
        await new ProjectCustody(db).Save(CheckoutCommand(project, source, held, bin, 2), Guid.NewGuid(), token);
        var posting = PersonalUse(await fixture.ReadProject(plan.Id)) with
            { Output = new ProjectOutput(set.EntityId, set.Revision, bin.Id, bin.Code, new(true, false)) };
        await new BuildProjects(db).RecordUse(posting, Guid.NewGuid(), token);
        return new(posting, delivery, part, bin);
    }

    private static FinishedTransferCommand FinishedMove(Guid id, int revision, (Guid Id, string Code) source,
        (Guid Id, string Code) destination) => new(Guid.NewGuid(), id, revision, source.Id, source.Code,
        destination.Id, destination.Code, "Move the inspected display unit");

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MovingTheFinishedUnitPreservesTheAssemblyReceiptAndValuesItsOriginalSlotsAtTheCurrentBin()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var shelf = await CustodyBin(db);
        var moves = new FinishedTransfers(db);
        var projects = new BuildProjects(db);
        var stock = new BinStock(db);
        var labels = new LocationRegistry(db);
        Task<Receipt> Move(FinishedTransferCommand cmd) => moves.Save(cmd, Guid.NewGuid(), token);
        Task<BinStockSnapshot> Bin(Guid bin) => stock.Snapshot(bin, token, true, true);
        Task<StockReceiptLot> Donor() => new StockReceiptLots(db).Read(build.Delivery.EntityId, null, null, 25, 25,
            token, partOuts: true, priceScaleSupported: true, finishedStock: true);
        async Task<string> Label(Guid bin)
        {
            var spelling = "Display-" + Guid.NewGuid().ToString("N")[..10];
            await labels.Save(new LocationLabelCommand
                { CommandId = Guid.NewGuid(), LocationId = bin, ExpectedRevision = 1, Label = spelling }, Guid.NewGuid(), token);
            return spelling.ToLowerInvariant();
        }

        var donor = await Donor();
        var original = await projects.UseEvidence(build.Posting.ProjectId, id, token);
        var sourceAlias = await Label(build.Bin.Id);
        var destAlias = await Label(shelf.Id);
        var outbound = FinishedMove(id, 1, build.Bin, shelf) with
            { ConfirmedSourceLocationCode = sourceAlias, ConfirmedDestinationLocationCode = destAlias };
        var initial = await moves.History(id, null, token);
        Assert.Equal((id, build.Bin.Id, 1), (initial.PositionId, initial.LocationId, initial.Revision));
        Assert.Empty(initial.Rows);
        foreach (var badScan in new[] {
            outbound with { ConfirmedSourceLocationCode = destAlias },
            outbound with { ConfirmedDestinationLocationCode = sourceAlias }
        })
            Assert.Equal("transfer_bin_confirmation_mismatch", (await Assert.ThrowsAsync<Fault>(() => Move(badScan))).Code);
        var received = await Move(outbound);
        Assert.Equal((id, 2, "finished-transfer"), (received.EntityId, received.Revision, received.Kind));
        Assert.Equal(received, await Move(outbound));
        Assert.Equal("command_mismatch", (await Assert.ThrowsAsync<Fault>(() => Move(outbound with { Reason = "Changed evidence" }))).Code);
        Assert.Equal(0L, (await Bin(build.Bin.Id)).PhysicalOnHand);
        var moved = Assert.Single((await Bin(shelf.Id)).FinishedInventory!);
        Assert.Equal((id, shelf.Id, original.OutputCatalog, build.Posting.Output!.SetContents),
            (moved.PositionId, moved.LocationId, moved.Catalog, moved.SetContents));

        var day = DateOnly.FromDateTime(original.RecordedAt);
        var valued = Assert.Single((await new FinancialReports(db).Read(day, day.AddDays(1), token)).FinishedInventory!,
            item => item.PositionId == id);
        Assert.Equal(shelf.Code, valued.BinCode);
        Assert.Equal(new FinishedValueCost("USD", "0.7", "0", true), Assert.Single(valued.Costs));
        var after = await projects.UseEvidence(build.Posting.ProjectId, id, token);
        Assert.Equal(original.Receipt, after.Receipt);
        Assert.Equal(build.Posting.Output, after.Command.Output);
        Assert.Equal(original.Materials.ToArray(), after.Materials.ToArray());
        var currentDonor = await Donor();
        Assert.Equal(donor.PurchaseRevision, currentDonor.PurchaseRevision);
        Assert.Equal(1, currentDonor.CurrentOnHandQuantity);
        Assert.Equal(0.4m, currentDonor.RemainingItemCostMinor);
        await new Receiving(db).Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = donor.PurchaseId, ExpectedRevision = currentDonor.PurchaseRevision,
            Currency = "USD", ComponentKind = "freight", AmountMinor = 5, Source = "Freight invoiced after moving the display"
        }, Guid.NewGuid(), token);
        var adjusted = Assert.Single((await new FinancialReports(db).Read(day, day.AddDays(1), token)).FinishedInventory!,
            item => item.PositionId == id);
        Assert.Equal(shelf.Code, adjusted.BinCode);
        Assert.Equal(new FinishedValueCost("USD", "0.7", "3", true), Assert.Single(adjusted.Costs));

        var back = FinishedMove(id, 2, shelf, build.Bin);
        var returned = await Move(back);
        Assert.Equal((id, 3), (returned.EntityId, returned.Revision));
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => Move(outbound with { CommandId = Guid.NewGuid() }))).Code);
        Assert.Equal(received, await Move(outbound));
        Assert.Equal(1L, (await Bin(build.Bin.Id)).PhysicalOnHand);
        Assert.Equal(0L, (await Bin(shelf.Id)).PhysicalOnHand);
        var history = await moves.History(id, null, token);
        Assert.Equal((build.Bin.Id, 3), (history.LocationId, history.Revision));
        Assert.Equal(new[] { back.CommandId, outbound.CommandId }, history.Rows.Select(row => row.CommandId).ToArray());
        var witness = history.Rows[1];
        Assert.Equal((received.CorrelationId, sourceAlias, destAlias, outbound.Reason, 2),
            (witness.CorrelationId, witness.SourceLocationCode, witness.DestinationLocationCode, witness.Reason, witness.Revision));
        Assert.True(witness.RecordedAt >= original.RecordedAt);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AFinishedUnitCanOnlyMoveOncePerRevisionAndCompetesWithPutawayForTheLastSpace()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var first = await CustodyBin(db);
        var second = await CustodyBin(db);
        var moves = new FinishedTransfers(db);
        var stock = new BinStock(db);
        Task<Receipt> Move(FinishedTransferCommand cmd) => moves.Save(cmd, Guid.NewGuid(), token);
        static async Task<(Receipt? Receipt, Fault? Failure)> TrySave(Task<Receipt> write)
        {
            try { return (await write, null); }
            catch (Fault fault) { return (null, fault); }
        }

        var rivals = await Task.WhenAll(TrySave(Move(FinishedMove(id, 1, build.Bin, first))),
            TrySave(Move(FinishedMove(id, 1, build.Bin, second))));
        Assert.Equal(2, Assert.Single(rivals, row => row.Receipt is not null).Receipt!.Revision);
        Assert.Equal("revision_conflict", Assert.Single(rivals, row => row.Failure is not null).Failure!.Code);
        var history = await moves.History(id, null, token);
        Assert.Single(history.Rows);
        var winner = history.LocationId == first.Id ? first : second;
        var other = winner == first ? second : first;
        Assert.Equal(1L, (await stock.Snapshot(winner.Id, token, true, true)).PhysicalOnHand);
        Assert.Equal(0L, (await stock.Snapshot(other.Id, token, true, true)).PhysicalOnHand);
        var destination = await CustodyBin(db);
        await new LocationCapacities(db).Save(new LocationCapacityCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 1, LocationId = destination.Id,
            PieceLimit = 1, Reason = "One available space"
        }, Guid.NewGuid(), token);
        var receiving = new Receiving(db);
        Task<Receipt> Save(ReceivingCommand cmd) => receiving.Save(cmd, Guid.NewGuid(), token);
        var purchase = await Save(new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = Guid.NewGuid().ToString("N"),
            Source = "Fictional new shipment", Currency = "USD", OrderedQuantity = 1, PendingChargeMinor = null
        });
        var delivery = await Save(new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = purchase.Revision,
            Reference = "Fictional new parcel", CatalogId = build.Part.EntityId, Quantity = 1, ItemCostMinor = null
        });
        var putaway = new PutawayCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = delivery.Revision,
            DeliveryId = delivery.EntityId, CatalogId = build.Part.EntityId, LocationId = destination.Id,
            ConfirmedLocationCode = destination.Code, Quantity = 1
        };
        var move = FinishedMove(id, 2, winner, destination);
        var competing = await Task.WhenAll(TrySave(Move(move)), TrySave(Save(putaway)));
        var accepted = Assert.Single(competing, r => r.Receipt is not null).Receipt!;
        Assert.Equal("location_capacity_exceeded", Assert.Single(competing, r => r.Failure is not null).Failure!.Code);
        var finishedWon = accepted.CommandId == move.CommandId;
        var bin = await stock.Snapshot(destination.Id, token, true, true);
        Assert.Equal(1L, bin.PhysicalOnHand);
        Assert.Equal(finishedWon ? 1 : 0, bin.FinishedInventory?.Count ?? 0);
        Assert.Equal(finishedWon ? 0 : 1, bin.Layers.Count);
        history = await moves.History(id, null, token);
        Assert.Equal(finishedWon ? destination.Id : winner.Id, history.LocationId);
        Assert.Equal(finishedWon ? 3 : 2, history.Revision);
        Assert.Equal(history.Revision - 1, history.Rows.Count);
        Assert.Equal(accepted, finishedWon ? await Move(move) : await Save(putaway));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedTransferHistoryPagesByRevisionAndAnArchivedSourceCanStillBeEmptied()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var moves = new FinishedTransfers(db);
        var shelf = await CustodyBin(db);
        for (var current = 1; current <= 26; current++)
        {
            var cmd = current % 2 == 1 ? FinishedMove(id, current, build.Bin, shelf) : FinishedMove(id, current, shelf, build.Bin);
            await moves.Save(cmd, Guid.NewGuid(), token);
        }
        var page = await moves.History(id, null, token);
        Assert.Equal(27, page.Revision);
        Assert.Equal(Enumerable.Range(3, 25).Reverse().ToArray(), page.Rows.Select(r => r.Revision).ToArray());
        Assert.Equal(3, page.NextBefore);
        await new LocationRegistry(db).Archive(new LocationArchiveCommand
        {
            CommandId = Guid.NewGuid(), LocationId = build.Bin.Id, ExpectedRevision = 1, ConfirmedLabel = build.Bin.Code,
            ExpectedPhysicalQuantity = 1, ExpectedPositionCount = 1, Reason = "Retire original tray"
        }, Guid.NewGuid(), token);
        await moves.Save(FinishedMove(id, 27, build.Bin, shelf), Guid.NewGuid(), token);
        var older = await moves.History(id, page.NextBefore, token);
        Assert.Equal((28, shelf.Id), (older.Revision, older.LocationId));
        Assert.Equal(2, Assert.Single(older.Rows).Revision);
        Assert.Null(older.NextBefore);
        var back = FinishedMove(id, 28, shelf, build.Bin);
        Assert.Equal("location_destination_archived", (await Assert.ThrowsAsync<Fault>(
            () => moves.Save(back, Guid.NewGuid(), token))).Code);
        Assert.Equal(28, (await moves.History(id, null, token)).Revision);
    }
}
