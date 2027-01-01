using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private static FinishedDraftCommand PrepareDraft(MovableBuild build)
    {
        var id = Guid.NewGuid();
        var output = build.Posting.Output!;
        return new(id, build.Posting.CommandId, 1, 0, 0, "create", id, build.Bin.Id, build.Bin.Code,
            output.CatalogId, output.CatalogRevision, "USD", 1299, "Checked the display model", true, output.SetContents);
    }

    private static async Task<(Receipt? Receipt, Fault? Error)> DraftResult(Task<Receipt> operation)
    {
        try { return (await operation, null); }
        catch (Fault fault) { return (null, fault); }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OnlyOneFinishedDraftCanUseAnExactUnitAndItsPriceFollowsTheItemUntilExplicitWithdrawal()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var drafts = new FinishedDrafts(db);
        Task<Receipt> Save(FinishedDraftCommand cmd) => drafts.Save(cmd, Guid.NewGuid(), token);
        var offer = PrepareDraft(build);
        var id = offer.PositionId;
        Assert.Empty((await drafts.History(id, null, token)).Rows);
        await AssertInspectionFault("invalid_finished_draft", () => Save(offer with { Confirmed = false }), 400);
        await AssertInspectionFault("invalid_finished_draft", () => Save(offer with { UnitPriceMinor = 0 }), 400);
        await AssertInspectionFault("invalid_finished_draft", () => Save(offer with { Currency = "usd" }), 400);
        await AssertInspectionFault("invalid_finished_draft", () => Save(offer with { ConfirmedLocationCode = "NOT-A-REAL-BIN" }));
        await AssertInspectionFault("revision_conflict", () => Save(offer with { CatalogRevision = 2 }));
        await AssertInspectionFault("revision_conflict", () => Save(offer with { SetContents = new(false, true) }));
        await AssertInspectionFault("revision_conflict", () => Save(offer with { SetContents = null }));
        var second = PrepareDraft(build) with { Currency = "JPY", UnitPriceMinor = 2150 };
        var race = await Task.WhenAll(DraftResult(Save(offer)), DraftResult(Save(second)));
        var winner = Assert.Single(race, r => r.Receipt is not null).Receipt!;
        Assert.Equal("revision_conflict", Assert.Single(race, r => r.Error is not null).Error!.Code);
        if (winner.CommandId == second.CommandId) offer = second;
        Assert.Equal((id, 1, "finished-draft"), (winner.EntityId, winner.Revision, winner.Kind));
        Assert.Equal(winner, await Save(offer));
        await AssertInspectionFault("command_mismatch", () => Save(offer with { UnitPriceMinor = 500 }));
        await AssertInspectionFault("finished_draft_conflict", () => Save(PrepareDraft(build) with { ExpectedDraftVersion = 1 }));
        var oldWithdrawal = offer with { Action = "withdraw", CommandId = Guid.NewGuid(), ExpectedDraftVersion = 1 };
        await AssertInspectionFault("revision_conflict", () => Save(oldWithdrawal with { UnitPriceMinor = 500 }));

        var dest = await CustodyBin(db);
        var moves = new FinishedTransfers(db);
        await moves.Save(FinishedMove(id, 1, build.Bin, dest), Guid.NewGuid(), token);
        await AssertInspectionFault("revision_conflict", () => Save(oldWithdrawal));
        var snapshot = await new BinStock(db).Snapshot(dest.Id, token, true, true);
        Assert.Equal(1L, snapshot.PhysicalOnHand);
        Assert.Equal(new FinishedDraftStatus(1, "create", offer.OfferId, offer.Currency, offer.UnitPriceMinor),
            Assert.Single(snapshot.FinishedInventory!).Draft);
        var withdraw = oldWithdrawal with { ExpectedRevision = 2, LocationId = dest.Id, ConfirmedLocationCode = dest.Code };
        var closed = await Save(withdraw);
        Assert.Equal(closed, await Save(withdraw));
        var history = await drafts.History(id, null, token);
        Assert.Equal((2, 2), (history.Revision, history.DraftVersion));
        Assert.Equal(new[] { dest.Id, build.Bin.Id }, history.Rows.Select(r => r.LocationId));
        Assert.All(history.Rows, r =>
            Assert.Equal((offer.OfferId, offer.SetContents, offer.UnitPriceMinor), (r.OfferId, r.SetContents, r.UnitPriceMinor)));
        Assert.Equal(winner.CorrelationId, Assert.Single((await drafts.History(id, 2, token)).Rows).CorrelationId);
        Assert.Equal(winner, await Save(offer));
        Assert.Equal("withdraw", (await drafts.History(id, null, token)).Rows[0].Action);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedLossAndWithdrawalCompeteForOneReductionAndRecoveryNeverRelists()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var offer = PrepareDraft(build);
        var id = offer.PositionId;
        var drafts = new FinishedDrafts(db);
        Task<Receipt> Save(FinishedDraftCommand cmd) => drafts.Save(cmd, Guid.NewGuid(), token);
        Task<Receipt> Post(FinishedDispositionCommand cmd) => new FinishedDispositions(db).Save(cmd, Guid.NewGuid(), token);
        await Save(offer);
        var missing = ObserveFinished(id, 1, 0, build.Bin, 0, "missing");
        await new FinishedInspections(db).Save(missing, Guid.NewGuid(), token);
        var loss = Disposition(id, 1, 1, "loss", missing.CommandId, build.Bin, build.Bin, "missing");
        await AssertInspectionFault("finished_draft_reduction", () => Post(loss));
        await AssertInspectionFault("finished_draft_reduction", () => Post(loss with { ReducedOfferId = Guid.NewGuid(), ReducedDraftVersion = 1 }));
        await AssertInspectionFault("finished_draft_reduction", () => Post(loss with { ReducedOfferId = offer.OfferId, ReducedDraftVersion = 3 }));
        var selected = loss with { ReducedOfferId = offer.OfferId, ReducedDraftVersion = 1 };
        var withdraw = offer with { Action = "withdraw", CommandId = Guid.NewGuid(), ExpectedDraftVersion = 1 };
        await AssertInspectionFault("revision_conflict", () => Save(withdraw));
        var race = await Task.WhenAll(DraftResult(Post(selected)), DraftResult(Save(withdraw with { ExpectedInspectionVersion = 1 })));
        var winner = Assert.Single(race, r => r.Receipt is not null).Receipt!;
        var other = Assert.Single(race, r => r.Error is not null).Error!;
        var closedByLoss = winner.CommandId == selected.CommandId;
        Assert.Equal(closedByLoss ? "revision_conflict" : "finished_draft_reduction", other.Code);
        if (!closedByLoss)
        {
            await AssertInspectionFault("finished_draft_conflict", () => Save(PrepareDraft(build) with
                { ExpectedInspectionVersion = 1, ExpectedDraftVersion = 2 }));
            await Post(loss);
        }
        var lost = (await drafts.History(id, null, token)).Rows[0];
        Assert.Equal((2, closedByLoss ? "loss" : "withdraw", offer.OfferId), (lost.Version, lost.Action, lost.OfferId));
        var proof = Assert.Single((await new FinishedTransfers(db).History(id, null, token)).Rows).Disposition!;
        Assert.Equal(closedByLoss ? offer.OfferId : (Guid?)null, proof.ReducedOfferId);
        var next = PrepareDraft(build) with { ExpectedRevision = 2, ExpectedInspectionVersion = 1, ExpectedDraftVersion = 2 };
        await AssertInspectionFault("finished_draft_conflict", () => Save(next));
        var found = Disposition(id, 2, 1, "recover", loss.CommandId, build.Bin, build.Bin, "uncertain");
        await Post(found);
        await AssertInspectionFault("finished_draft_conflict", () => Save(next with { ExpectedRevision = 3 }));
        await Post(Disposition(id, 3, 1, "release", found.CommandId, build.Bin, build.Bin, "match", offer.SetContents));
        Assert.Equal(lost, (await drafts.History(id, null, token)).Rows[0]);
        Assert.Equal(3, (await Save(next with { ExpectedRevision = 4 })).Revision);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AConcurrentTransferCannotStrandABackedUnitOrAdmitTheOldBinAfterTheMove()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var id = build.Posting.CommandId;
        var shelf = await CustodyBin(db);
        var drafts = new FinishedDrafts(db);
        Task<Receipt> Save(FinishedDraftCommand cmd) => drafts.Save(cmd, Guid.NewGuid(), token);
        var first = PrepareDraft(build);
        var move = new FinishedTransfers(db).Save(FinishedMove(id, 1, build.Bin, shelf), Guid.NewGuid(), token);
        var racing = await DraftResult(Save(first));
        Assert.Equal(2, (await move).Revision);
        if (racing.Error is not null)
        {
            Assert.Equal("revision_conflict", racing.Error.Code);
            first = first with { LocationId = shelf.Id, ConfirmedLocationCode = shelf.Code, ExpectedRevision = 2 };
            await Save(first);
        }
        var after = await drafts.History(id, null, token);
        Assert.Equal((shelf.Id, 2, 1), (after.LocationId, after.Revision, after.DraftVersion));
        Assert.Equal(first.LocationId, Assert.Single(after.Rows).LocationId);
        var active = first;
        for (var version = 1; version <= 26; version++)
        {
            active = (version % 2 == 1 ? active with { Action = "withdraw", CommandId = Guid.NewGuid() } : PrepareDraft(build))
                with { ExpectedDraftVersion = version, ExpectedRevision = 2, LocationId = shelf.Id, ConfirmedLocationCode = shelf.Code };
            await Save(active);
        }
        var page = await drafts.History(id, null, token);
        Assert.Equal(25, page.Rows.Count);
        Assert.Equal(3, page.NextBefore);
        var older = await drafts.History(id, page.NextBefore, token);
        Assert.Null(older.NextBefore);
        Assert.Equal(new[] { 2, 1 }, older.Rows.Select(r => r.Version));
        var matches = await new StockRegister(db).Search(first.OfferId.ToString(), "set", null, null, null, 5, token);
        Assert.Equal(active.OfferId, Assert.Single(matches.Finished!.Rows).Draft!.OfferId);
    }
}
