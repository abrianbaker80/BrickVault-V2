using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    private static readonly CatalogRow DisplaySet = new(Guid.NewGuid(), 1, "set", "TRAIN-110", null,
        "Training hall", null, "not-applicable", "used", "complete", "Fictional warehouse", "operator-owned",
        "confirmed", true);

    private static readonly ObservedInventoryLot DisplayLot = new("41510", "Y", DisplaySet.ItemNumber, "SET", "U",
        "C", 0, 1, "", false, null, "12.9900");

    [Fact]
    public void FinishedSetComparisonCannotInferBoxOrInstructionsFromTheCatalogOrListingText()
    {
        string[] Compare(ObservedInventoryLot lot) => LotOwnership.FinishedDifferences(DisplaySet, "USD", 1299, lot).ToArray();
        Assert.Equal(new[] { "set_contents_unverified" }, Compare(DisplayLot));
        var described = DisplayLot with { Description = "Complete with box and printed instructions" };
        Assert.Equal(new[] { "set_contents_unverified", "description_review_required" }, Compare(described));
        Assert.Contains("unit_price_mismatch", Compare(DisplayLot with { UnitPrice = "12.9901" }));
        Assert.Contains("observed_price_unknown", Compare(DisplayLot with { UnitPrice = null }));
        Assert.DoesNotContain("unit_price_mismatch", LotOwnership.FinishedDifferences(DisplaySet, "EUR", 1300, DisplayLot));
        var differences = Compare(DisplayLot with { Scope = "S", IsStockRoom = true, StockRoomId = "A", Quantity = 2 });
        Assert.Contains("quantity_mismatch", differences);
        Assert.Contains("stockroom_only", differences);
        Assert.Contains("quantity_mismatch", Compare(DisplayLot with { Quantity = 0 }));
    }

    [Fact]
    public void FinishedListingsUseTheSameStrictVariantChecksAsReceiptOffers()
    {
        foreach (var wrong in new[] { DisplayLot with { ItemNumber = "TRAIN-111" }, DisplayLot with { ItemType = "PART" },
                     DisplayLot with { Condition = "N" }, DisplayLot with { ColorId = 1 }, DisplayLot with { Completeness = "B" } })
            Assert.Contains("catalog_identity_mismatch", LotOwnership.FinishedDifferences(DisplaySet, "USD", 1299, wrong));

        var catalog = DisplaySet with { ItemType = "minifigure", ColorState = "known", ColorId = 7, Completeness = "not-applicable" };
        var lot = DisplayLot with { ItemType = "MINIFIG", ColorId = 7, Completeness = null };
        Assert.Empty(LotOwnership.FinishedDifferences(catalog, "USD", 1299, lot));
        Assert.Contains("catalog_identity_mismatch", LotOwnership.FinishedDifferences(catalog with { Variant = "Other" }, "USD", 1299, lot));
        Assert.Contains("catalog_identity_mismatch", LotOwnership.FinishedDifferences(catalog with { ColorState = "unknown" }, "USD", 1299, lot));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedComparisonIsScopedToTheExactUnitAndNeverFallsBackToAnotherOffer()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var build = await AssembleForTransfer(fixture, db, token);
        var draft = PrepareDraft(build) with { Currency = "EUR" };
        var position = draft.PositionId;
        var drafts = new FinishedDrafts(db);
        var lots = new LotOwnership(db);
        Task<FinishedDraftComparison> Compare(Guid id, Guid offer) =>
            lots.CompareFinished(id, offer, "9223372036854775807", token, ownershipSupported: true);

        async Task Conflict(Guid id, Guid offer)
        {
            var fault = await Assert.ThrowsAsync<Fault>(() => Compare(id, offer));
            Assert.Equal((409, "finished_draft_conflict"), (fault.Status, fault.Code));
        }

        await Conflict(position, draft.OfferId);
        var receipt = await drafts.Save(draft, Guid.NewGuid(), token);
        var page = await Compare(position, draft.OfferId);
        Assert.Equal("bricklink-simulator", page.Source);
        Assert.Equal("9223372036854775807", page.InventoryId);
        Assert.Equal((build.Posting.ProjectId, position, draft.OfferId, draft.LocationId, 1, 1, 0),
            (page.ProjectId, page.PositionId, page.OfferId, page.LocationId, page.DraftVersion, page.StockRevision, page.InspectionVersion));
        Assert.Equal((draft.CatalogId, draft.CatalogRevision, draft.SetContents, draft.UnitPriceMinor, "EUR"),
            (page.CatalogId, page.CatalogRevision, page.SetContents, page.UnitPriceMinor, page.Currency));
        Assert.Contains("price_currency_unverified", page.Issues);
        Assert.Null(page.Lot);
        Assert.Empty(page.Owners);
        await Conflict(Guid.NewGuid(), draft.OfferId);
        await Conflict(position, Guid.NewGuid());
        foreach (var input in new[] { "0", "015", "-5", "3.1", " 3", "9223372036854775808" })
            Assert.Equal(400, (await Assert.ThrowsAsync<Fault>(() =>
                lots.CompareFinished(position, draft.OfferId, input, token, ownershipSupported: false))).Status);

        var dest = await CustodyBin(db);
        await new FinishedTransfers(db).Save(FinishedMove(position, 1, build.Bin, dest), Guid.NewGuid(), token);
        var moved = await Compare(position, draft.OfferId);
        Assert.Equal((2, dest.Id), (moved.StockRevision, moved.LocationId));
        var counts = new FinishedInspections(db);
        await counts.Save(ObserveFinished(position, 2, 0, dest, 0, "missing"), Guid.NewGuid(), token);
        await Conflict(position, draft.OfferId);
        await counts.Save(ObserveFinished(position, 2, 1, dest, 1, "match", draft.SetContents) with { CloseReview = true },
            Guid.NewGuid(), token);
        Assert.Equal(2, (await Compare(position, draft.OfferId)).InspectionVersion);
        Assert.Equal(receipt, await drafts.Save(draft, Guid.NewGuid(), token));
        Assert.Single((await drafts.History(position, null, token)).Rows);
        await drafts.Save(draft with { Action = "withdraw", CommandId = Guid.NewGuid(), ExpectedDraftVersion = 1,
            ExpectedRevision = 2, ExpectedInspectionVersion = 2, LocationId = dest.Id, ConfirmedLocationCode = dest.Code },
            Guid.NewGuid(), token);
        await Conflict(position, draft.OfferId);
        var replacement = PrepareDraft(build) with { ExpectedDraftVersion = 2, ExpectedRevision = 2,
            ExpectedInspectionVersion = 2, LocationId = dest.Id, ConfirmedLocationCode = dest.Code };
        await drafts.Save(replacement, Guid.NewGuid(), token);
        await Conflict(position, draft.OfferId);
        Assert.Equal(3, (await Compare(position, replacement.OfferId)).DraftVersion);
    }
}
