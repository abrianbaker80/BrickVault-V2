using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private static FinishedDispositionCommand Disposition(Guid id, int revision, int inspection, string action,
        Guid reference, (Guid Id, string Code) source, (Guid Id, string Code) destination, string assessment,
        SetContents? contents = null) => new(Guid.NewGuid(), id, revision, inspection, action, reference,
            source.Id, source.Code, destination.Id, destination.Code, assessment, "Checked the unit and both bin labels", true, contents);

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task WitnessedLossAndInspectedRecoveryPreserveOneFinishedPositionAndItsOriginalReceipts()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var output = build.Posting.Output!;
        var shelf = await CustodyBin(db);
        var counts = new FinishedInspections(db);
        var moves = new FinishedTransfers(db);
        var records = new FinishedDispositions(db);
        var stock = new StockRegister(db);
        Task<Receipt> Post(FinishedDispositionCommand cmd) => records.Save(cmd, Guid.NewGuid(), token);
        Task<BinStockSnapshot> Bin(Guid bin) => new BinStock(db).Snapshot(bin, token, true, true);
        Task<StockRegisterPage> Exceptions() => stock.Search(null, null, null, id, null, 5, token, finishedExceptions: true);
        var before = await new BuildProjects(db).UseEvidence(build.Posting.ProjectId, id, token);
        var shortage = ObserveFinished(id, 1, 0, build.Bin, 0, "missing");
        var witness = await counts.Save(shortage, Guid.NewGuid(), token);
        var loss = Disposition(id, 1, 1, "loss", witness.CommandId, build.Bin, build.Bin, "missing");
        await AssertInspectionFault("revision_conflict", () => Post(loss with { ReferenceId = Guid.NewGuid() }));
        await AssertInspectionFault("invalid_finished_disposition", () => Post(loss with { Confirmed = false }), 400);
        var lost = await Post(loss);
        Assert.Equal((id, 2, "finished-disposition"), (lost.EntityId, lost.Revision, lost.Kind));
        Assert.Equal(lost, await Post(loss));
        await AssertInspectionFault("command_mismatch", () => Post(loss with { Reason = "Changed loss evidence" }));
        Assert.Equal(0L, (await Bin(build.Bin.Id)).PhysicalOnHand);
        var exceptions = await Exceptions();
        Assert.Equal((1L, 0L, 1L), (exceptions.MatchingPositions, exceptions.MatchingUnits, exceptions.Finished!.MatchingLost));
        var lostState = new FinishedDispositionStatus("lost", 2, loss.CommandId, loss.CommandId);
        Assert.Equal(lostState, Assert.Single(exceptions.Finished.Rows).Disposition);
        var inspection = await counts.History(id, null, token);
        Assert.Equal(lostState, inspection.Disposition);
        Assert.False(inspection.ReviewRequired);
        Assert.True(Assert.Single(inspection.Rows).ReviewRequired);
        Assert.Equal(witness, await counts.Save(shortage, Guid.NewGuid(), token, dispositionsSupported: false));
        await AssertInspectionFault("finished_dispositions_upgrade_required", () => counts.Save(
            ObserveFinished(id, 2, 1, build.Bin, 1, "match", output.SetContents), Guid.NewGuid(), token, false), 426);

        var recovered = Disposition(id, 2, 1, "recover", lost.CommandId, build.Bin, shelf, "damaged");
        await AssertInspectionFault("invalid_finished_disposition", () => Post(recovered with { ConfirmedDestinationLocationCode = build.Bin.Code }));
        var quarantine = await Post(recovered);
        Assert.Equal(3, quarantine.Revision);
        Assert.Equal(1L, (await Bin(shelf.Id)).PhysicalOnHand);
        exceptions = await Exceptions();
        Assert.Equal((1L, 1L, 0L), (exceptions.MatchingPositions, exceptions.MatchingUnits, exceptions.Finished!.MatchingLost));
        Assert.Equal("quarantined", Assert.Single(exceptions.Finished.Rows).Disposition!.State);
        var back = FinishedMove(id, 3, shelf, build.Bin) with { ExpectedInspectionVersion = 1 };
        await AssertInspectionFault("finished_review_required", () => moves.Save(back, Guid.NewGuid(), token));
        await AssertInspectionFault("revision_conflict", () => Post(recovered with { CommandId = Guid.NewGuid(), ExpectedRevision = 3,
            SourceLocationId = shelf.Id, ConfirmedSourceLocationCode = shelf.Code }));
        var release = Disposition(id, 3, 1, "release", recovered.CommandId, shelf, shelf, "match", output.SetContents);
        await AssertInspectionFault("invalid_finished_disposition", () => Post(release with { ObservedContents = new(false, false) }));
        var damaged = ObserveFinished(id, 3, 1, shelf, 1, "damaged");
        await counts.Save(damaged, Guid.NewGuid(), token);
        await AssertInspectionFault("revision_conflict", () => Post(release with { ExpectedInspectionVersion = 2 }));
        await counts.Save(ObserveFinished(id, 3, 2, shelf, 1, "match", output.SetContents) with { CloseReview = true }, Guid.NewGuid(), token);
        // New arrivals are prohibited after a lock and archive. The existing
        // unit can still clear quarantine in place and leave the retired bin.
        await new BinLocks(db).Save(new BinLockCommand
        {
            CommandId = Guid.NewGuid(), LocationId = shelf.Id, ExpectedVersion = 0,
            CatalogId = build.Part.EntityId, CatalogRevision = build.Part.Revision
        }, Guid.NewGuid(), token);
        await new LocationRegistry(db).Archive(new LocationArchiveCommand
        {
            CommandId = Guid.NewGuid(), LocationId = shelf.Id, ExpectedRevision = 1, ConfirmedLabel = shelf.Code,
            ExpectedPhysicalQuantity = 1, ExpectedPositionCount = 1, Reason = "Retired quarantine shelf"
        }, Guid.NewGuid(), token);
        var released = await Post(release with { ExpectedInspectionVersion = 3 });
        Assert.Equal(4, released.Revision);
        Assert.Equal(0L, (await Exceptions()).MatchingPositions);
        var available = new FinishedDispositionStatus("available", 4, released.CommandId, lost.CommandId);
        Assert.Equal(available, Assert.Single((await Bin(shelf.Id)).FinishedInventory!).Disposition);
        var move = back with { ExpectedRevision = 4, ExpectedInspectionVersion = 3 };
        await AssertInspectionFault("finished_dispositions_upgrade_required", () => moves.Save(move, Guid.NewGuid(), token, false), 426);
        var moved = await moves.Save(move, Guid.NewGuid(), token);
        Assert.Equal(5, moved.Revision);
        var history = await moves.History(id, null, token);
        Assert.Equal(available, history.Disposition);
        Assert.Equal(new[] { 5, 4, 3, 2 }, history.Rows.Select(r => r.Revision).ToArray());
        Assert.Null(history.Rows[0].Disposition);
        Assert.Equal(new FinishedDispositionEvidence("release", recovered.CommandId, "match", output.SetContents, "available", lost.CommandId),
            history.Rows[1].Disposition);
        Assert.Equal(new FinishedDispositionEvidence("recover", lost.CommandId, "damaged", null, "quarantined", lost.CommandId),
            history.Rows[2].Disposition);
        var originalLoss = Assert.Single((await moves.History(id, 3, token)).Rows);
        Assert.Equal(lost.CorrelationId, originalLoss.CorrelationId);
        Assert.Equal(new FinishedDispositionEvidence("loss", shortage.CommandId, "missing", null, "lost", lost.CommandId), originalLoss.Disposition);
        var after = await new BuildProjects(db).UseEvidence(build.Posting.ProjectId, id, token);
        Assert.Equal(before.Materials.ToArray(), after.Materials.ToArray());
        Assert.Equal(before.Receipt, after.Receipt);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task RecheckAndLossSerializeAndOnlyOneInspectedRecoveryCanRestoreTheUnit()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var counts = new FinishedInspections(db);
        var records = new FinishedDispositions(db);
        Task<Receipt> Save(FinishedDispositionCommand cmd) => records.Save(cmd, Guid.NewGuid(), token);
        var missing = ObserveFinished(id, 1, 0, build.Bin, 0, "missing");
        await counts.Save(missing, Guid.NewGuid(), token);
        var loss = Disposition(id, 1, 1, "loss", missing.CommandId, build.Bin, build.Bin, "missing");
        var clean = ObserveFinished(id, 1, 1, build.Bin, 1, "match", build.Posting.Output!.SetContents);
        static async Task<(Receipt? Receipt, Fault? Fault)> TryWrite(Task<Receipt> pending)
        {
            try { return (await pending, null); }
            catch (Fault fault) { return (null, fault); }
        }
        var results = await Task.WhenAll(TryWrite(Save(loss)), TryWrite(counts.Save(clean, Guid.NewGuid(), token)));
        var winner = Assert.Single(results, r => r.Receipt is not null).Receipt!;
        Assert.Equal("revision_conflict", Assert.Single(results, r => r.Fault is not null).Fault!.Code);
        var version = 1;
        if (winner.CommandId == clean.CommandId)
        {
            var fresh = await counts.Save(missing with { CommandId = Guid.NewGuid(), ExpectedInspectionVersion = 2 }, Guid.NewGuid(), token);
            version = fresh.Revision;
            loss = loss with { CommandId = Guid.NewGuid(), ReferenceId = fresh.CommandId, ExpectedInspectionVersion = version };
            await Save(loss);
        }
        var recovery = Disposition(id, 2, version, "recover", loss.CommandId, build.Bin, build.Bin, "match", build.Posting.Output.SetContents);
        var full = await fixture.Receive(await fixture.Catalog("Fictional shelf filler"), 1);
        await new LocationCapacities(db).Save(new LocationCapacityCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 1, LocationId = full.LocationId, PieceLimit = 1, Reason = "One measured space"
        }, Guid.NewGuid(), token);
        await AssertInspectionFault("location_capacity_exceeded", () => Save(recovery with
        {
            DestinationLocationId = full.LocationId, ConfirmedDestinationLocationCode = full.Code
        }));
        var duplicates = await Task.WhenAll(TryWrite(Save(recovery)), TryWrite(Save(recovery with { CommandId = Guid.NewGuid() })));
        var restored = Assert.Single(duplicates, r => r.Receipt is not null).Receipt!;
        Assert.Equal("revision_conflict", Assert.Single(duplicates, r => r.Fault is not null).Fault!.Code);
        Assert.Equal(3, restored.Revision);
        var bin = await new BinStock(db).Snapshot(build.Bin.Id, token, true, true);
        Assert.Equal(1L, bin.PhysicalOnHand);
        Assert.Equal(new FinishedDispositionStatus("available", 3, restored.CommandId, loss.CommandId),
            Assert.Single(bin.FinishedInventory!).Disposition);
    }
}
