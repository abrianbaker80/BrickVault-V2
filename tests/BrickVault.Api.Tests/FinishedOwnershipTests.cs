using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    public void FinishedLinkNeedsExplicitInspectionAndExactListingIdentity()
    {
        var command = new FinishedOwnershipCommand(Guid.NewGuid(), Guid.NewGuid(), 1, 0, 1, 0, "bind", Guid.NewGuid(),
            Guid.NewGuid(), "A-001", Guid.NewGuid(), 1, "USD", 1250, Guid.NewGuid(), "9223372036854775807",
            "Used display model", "Checked against the listing", true, new(true, false));
        Assert.Equal(long.MaxValue, command.Validate());
        foreach (var invalid in new[] { command with { Confirmed = false }, command with { Action = "publish" },
            command with { ExpectedDraftVersion = 0 }, command with { InventoryId = "012" },
            command with { ExpectedOwnershipVersion = -1 }, command with { Description = null! },
            command with { SweepId = Guid.Empty }, command with { Reason = " " },
            command with { Currency = "EUR" }, command with { UnitPriceMinor = 0 } })
            Assert.Equal("invalid_finished_ownership", Assert.Throws<Fault>(() => invalid.Validate()).Code);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ALocalDraftAndAnEnteredNumberAloneNeverIdentifyTheUnitAsListed()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var draft = PrepareDraft(build);
        var command = new FinishedOwnershipCommand(Guid.NewGuid(), draft.PositionId, 1, 0, 1, 0, "bind", draft.OfferId,
            draft.LocationId, draft.ConfirmedLocationCode, draft.CatalogId, draft.CatalogRevision, "USD",
            draft.UnitPriceMinor, Guid.NewGuid(), "21189", "", "Checked against the listing", true, draft.SetContents);
        var lots = new LotOwnership(db);
        async Task Refuse(FinishedOwnershipCommand attempt)
        {
            var error = await Assert.ThrowsAsync<Fault>(() => lots.SaveFinished(attempt, Guid.NewGuid(), token));
            Assert.Equal((409, "finished_ownership_conflict"), (error.Status, error.Code));
        }
        await Refuse(command);
        await new FinishedDrafts(db).Save(draft, Guid.NewGuid(), token);
        await Refuse(command);
        await Refuse(command with { ExpectedOwnershipVersion = 1, Action = "retire" });
        await Refuse(command with { CatalogId = Guid.NewGuid() });
        await Refuse(command with { UnitPriceMinor = 1300 });
        var history = await lots.FinishedHistory(draft.PositionId, null, token);
        Assert.Empty(history.Rows);
        Assert.Equal(0, history.OwnershipVersion);
        Assert.Null(history.NextBefore);
    }
}
