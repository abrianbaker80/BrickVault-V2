using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private static FinishedInspectionCommand ObserveFinished(Guid id, int revision, int version,
        (Guid Id, string Code) bin, int quantity, string assessment, SetContents? contents = null) =>
        new(Guid.NewGuid(), id, revision, version, bin.Id, bin.Code, quantity, assessment,
            "Inspected the finished item at the labeled bin", false, contents);

    private static async Task AssertInspectionFault(string code, Func<Task<Receipt>> operation, int status = 409)
    {
        var fault = await Assert.ThrowsAsync<Fault>(operation);
        Assert.Equal((status, code), (fault.Status, fault.Code));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedDiscrepanciesPreserveStockAndBasisUntilExplicitClosureAtTheScannedBin()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var contents = build.Posting.Output!.SetContents!;
        var inspections = new FinishedInspections(db);
        Task<Receipt> Save(FinishedInspectionCommand command) => inspections.Save(command, Guid.NewGuid(), token);
        var evidence = await new BuildProjects(db).UseEvidence(build.Posting.ProjectId, id, token);
        var day = DateOnly.FromDateTime(evidence.RecordedAt);
        var labels = new LocationRegistry(db);
        var alias = "Verify-" + Guid.NewGuid().ToString("N")[..12];
        var registration = await labels.Save(new LocationLabelCommand
        {
            CommandId = Guid.NewGuid(), LocationId = build.Bin.Id, ExpectedRevision = 1, Label = alias
        }, Guid.NewGuid(), token);
        var scan = (Id: build.Bin.Id, Code: alias.ToLowerInvariant());
        var history = await inspections.History(id, null, token);
        Assert.Empty(history.Rows);
        Assert.Equal((1, 0, false), (history.Revision, history.InspectionVersion, history.ReviewRequired));
        var missing = ObserveFinished(id, 1, 0, scan, 0, "missing");
        await AssertInspectionFault("invalid_finished_inspection", () => Save(missing with { ConfirmedLocationCode = "UNREGISTERED" }));
        await AssertInspectionFault("invalid_finished_inspection", () => Save(missing with { CountedQuantity = 1 }), 400);
        await AssertInspectionFault("invalid_finished_inspection", () => Save(ObserveFinished(id, 1, 0, scan, 1, "match")));
        await AssertInspectionFault("invalid_finished_inspection", () => Save(
            ObserveFinished(id, 1, 0, scan, 1, "match", contents) with { CloseReview = true }));

        var first = await Save(missing);
        Assert.Equal((id, 1, "finished-inspection"), (first.EntityId, first.Revision, first.Kind));
        var firstRow = Assert.Single((await inspections.History(id, null, token)).Rows);
        Assert.Equal((first.CorrelationId, scan.Code, registration.Revision, 0, "missing"),
            (firstRow.CorrelationId, firstRow.LocationCode, firstRow.LocationRevision, firstRow.CountedQuantity, firstRow.Assessment));
        Assert.Equal(missing.CommandId, firstRow.DiscrepancyId);
        Assert.True(firstRow.ReviewRequired);

        async Task CheckInventory(FinishedInspectionStatus expected)
        {
            var bin = await new BinStock(db).Snapshot(build.Bin.Id, token, true, true);
            Assert.Equal(1L, bin.PhysicalOnHand);
            var unit = Assert.Single(bin.FinishedInventory!);
            Assert.Equal(contents, unit.SetContents);
            Assert.Equal(expected, unit.Inspection);
            var register = await new StockRegister(db).Search(id.ToString(), null, null, null, null, 5, token, true, true);
            Assert.Equal(1L, register.MatchingUnits);
            Assert.Equal(expected, Assert.Single(register.Finished!.Rows).Inspection);
            var report = await new FinancialReports(db).Read(day, day.AddDays(1), token);
            var value = Assert.Single(report.FinishedInventory!, row => row.PositionId == id);
            Assert.Equal(expected, value.Inspection);
            Assert.Equal(new FinishedValueCost("USD", "0.7", "0", true), Assert.Single(value.Costs));
            var facts = report.Facts.Where(row => row.ExternalReference == build.Posting.ProjectId.ToString()).ToArray();
            Assert.Equal(0.007m, Assert.Single(facts, row => row.Kind == "finished-build-material").Amount);
            Assert.All(facts, row => Assert.Equal("basis-transfer", row.Basis));
        }
        await CheckInventory(new(1, 1, 0, "missing", true, true));
        await Save(ObserveFinished(id, 1, 1, scan, 3, "extra"));
        await CheckInventory(new(2, 1, 3, "extra", true, true));
        await Save(ObserveFinished(id, 1, 2, scan, 1, "damaged"));
        var wrongContents = ObserveFinished(id, 1, 3, scan, 1, "match", new(false, true));
        await AssertInspectionFault("invalid_finished_inspection", () => Save(wrongContents with { CloseReview = true }));
        await Save(wrongContents);
        await CheckInventory(new(4, 1, 1, "contents-differ", true, true));
        var witness = ObserveFinished(id, 1, 4, scan, 1, "match", contents);
        await Save(witness);
        history = await inspections.History(id, null, token);
        Assert.True(history.ReviewRequired);
        Assert.All(history.Rows, row => Assert.Equal(missing.CommandId, row.DiscrepancyId));
        Assert.Equal(wrongContents.ObservedContents, history.Rows[1].ObservedContents);
        var close = witness with { CommandId = Guid.NewGuid(), ExpectedInspectionVersion = 5, CloseReview = true };
        await Save(close);
        history = await inspections.History(id, null, token);
        Assert.False(history.ReviewRequired);
        Assert.True(history.Rows[0].ClosedReview);
        Assert.Equal(missing.CommandId, history.Rows[0].DiscrepancyId);
        Assert.Equal(first, await Save(missing));
        await AssertInspectionFault("command_mismatch", () => Save(missing with { Reason = "Different inspection" }));
        await CheckInventory(new(6, 1, 1, "match", false, true));
        var donor = await new StockReceiptLots(db).Read(build.Delivery.EntityId, null, null, 25, 25, token,
            partOuts: true, priceScaleSupported: true, finishedStock: true);
        Assert.Equal((1, 0.4m), (donor.CurrentOnHandQuantity, donor.RemainingItemCostMinor));
        var after = await new BuildProjects(db).UseEvidence(build.Posting.ProjectId, id, token);
        Assert.Equal(evidence.Receipt, after.Receipt);
        Assert.Equal(evidence.Materials.ToArray(), after.Materials.ToArray());
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ReviewBlocksNewMovesButKeepsPastTransferReceiptsAndChecksBothVersionsAfterReturn()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var shelf = await CustodyBin(db);
        var inspections = new FinishedInspections(db);
        var moves = new FinishedTransfers(db);
        Task<Receipt> Save(FinishedInspectionCommand command) => inspections.Save(command, Guid.NewGuid(), token);
        Task<Receipt> Move(FinishedTransferCommand command) => moves.Save(command, Guid.NewGuid(), token);
        var outbound = FinishedMove(id, 1, build.Bin, shelf);
        var moved = await Move(outbound);
        var changedContents = ObserveFinished(id, 2, 0, shelf, 1, "match", new(true, true));
        await Save(changedContents);
        var discrepancy = Assert.Single((await inspections.History(id, null, token)).Rows);
        Assert.True(discrepancy.ReviewRequired);
        Assert.Equal(changedContents.CommandId, discrepancy.DiscrepancyId);
        var back = FinishedMove(id, 2, shelf, build.Bin) with { ExpectedInspectionVersion = 1 };
        await AssertInspectionFault("finished_review_required", () => Move(back));
        Assert.Equal(moved, await Move(outbound));
        await Save(ObserveFinished(id, 2, 1, shelf, 1, "match", build.Posting.Output!.SetContents) with { CloseReview = true });
        await AssertInspectionFault("revision_conflict", () => Move(back));
        await Move(back with { ExpectedInspectionVersion = 2 });
        var bin = await new BinStock(db).Snapshot(build.Bin.Id, token, true, true);
        Assert.Equal(new FinishedInspectionStatus(2, 2, 1, "match", false, false), Assert.Single(bin.FinishedInventory!).Inspection);
        await AssertInspectionFault("revision_conflict", () => Save(ObserveFinished(id, 1, 2, build.Bin, 0, "missing")));
        await AssertInspectionFault("revision_conflict", () => Save(ObserveFinished(id, 3, 1, build.Bin, 0, "missing")));
        Assert.Equal(2, (await inspections.History(id, null, token)).InspectionVersion);
        Assert.Equal(3, (await moves.History(id, null, token)).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task TwoInspectionsAndACompetingTransferCannotUseTheSameWitness()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var shelf = await CustodyBin(db);
        var inspections = new FinishedInspections(db);
        var moves = new FinishedTransfers(db);
        Task<Receipt> Save(FinishedInspectionCommand command) => inspections.Save(command, Guid.NewGuid(), token);
        static async Task<(Receipt? Receipt, Fault? Fault)> Attempt(Task<Receipt> pending)
        {
            try { return (await pending, null); }
            catch (Fault fault) { return (null, fault); }
        }
        var observation = ObserveFinished(id, 1, 0, build.Bin, 1, "match", build.Posting.Output!.SetContents);
        var counts = await Task.WhenAll(Attempt(Save(observation)), Attempt(Save(observation with { CommandId = Guid.NewGuid() })));
        var accepted = Assert.Single(counts, r => r.Receipt is not null).Receipt!;
        Assert.Equal("revision_conflict", Assert.Single(counts, r => r.Fault is not null).Fault!.Code);
        Assert.Equal(accepted.CommandId, Assert.Single((await inspections.History(id, null, token)).Rows).CommandId);

        var missing = ObserveFinished(id, 1, 1, build.Bin, 0, "missing");
        var transfer = FinishedMove(id, 1, build.Bin, shelf) with { ExpectedInspectionVersion = 1 };
        var race = await Task.WhenAll(Attempt(Save(missing)), Attempt(moves.Save(transfer, Guid.NewGuid(), token)));
        var counted = Assert.Single(race, r => r.Receipt is not null).Receipt!.CommandId == missing.CommandId;
        Assert.Equal(counted ? "finished_review_required" : "revision_conflict", Assert.Single(race, r => r.Fault is not null).Fault!.Code);
        var history = await inspections.History(id, null, token);
        Assert.Equal((counted ? 1 : 2, counted ? 2 : 1, counted ? build.Bin.Id : shelf.Id, counted),
            (history.Revision, history.InspectionVersion, history.LocationId, history.ReviewRequired));
        Assert.Equal(counted ? 0 : 1, (await moves.History(id, null, token)).Rows.Count);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ArchivedBinInspectionsRemainTraceableAcrossPageBoundaries()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var archive = await new LocationRegistry(db).Archive(new LocationArchiveCommand
        {
            CommandId = Guid.NewGuid(), LocationId = build.Bin.Id, ExpectedRevision = 1, ConfirmedLabel = build.Bin.Code,
            ExpectedPhysicalQuantity = 1, ExpectedPositionCount = 1, Reason = "Retired tray still awaiting collection"
        }, Guid.NewGuid(), token);
        var inspections = new FinishedInspections(db);
        var missing = ObserveFinished(id, 1, 0, build.Bin, 0, "missing");
        await inspections.Save(missing, Guid.NewGuid(), token);
        for (var version = 1; version < 26; version++)
            await inspections.Save(ObserveFinished(id, 1, version, build.Bin, 1, "uncertain"), Guid.NewGuid(), token);
        var page = await inspections.History(id, null, token);
        Assert.Equal(Enumerable.Range(2, 25).Reverse().ToArray(), page.Rows.Select(r => r.Version).ToArray());
        Assert.Equal(2, page.NextBefore);
        Assert.All(page.Rows, row => Assert.Equal(archive.Revision, row.LocationRevision));
        var closed = ObserveFinished(id, 1, 26, build.Bin, 1, "match", build.Posting.Output!.SetContents) with { CloseReview = true };
        await inspections.Save(closed, Guid.NewGuid(), token);
        var older = await inspections.History(id, page.NextBefore, token);
        Assert.Equal((1, 27, false), (older.Revision, older.InspectionVersion, older.ReviewRequired));
        var original = Assert.Single(older.Rows);
        Assert.Equal(missing.CommandId, original.CommandId);
        Assert.True(original.ReviewRequired);
        Assert.Null(older.NextBefore);
    }
}
