using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class StorageRulesTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PartOutSuggestionsFreeOnlyConsumedUnitsAndIncludeRetainedPieces()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var token = fixture.Token;
        var source = await fixture.Catalog("Fictional boxed set", color: null, itemType: "set");
        var component = await fixture.Catalog("Fictional long rail");
        var bin = await fixture.Bin("Boxed set and sorted rails");
        await fixture.Rules.Save(ItemRule(component, 400, 20, 10), Guid.NewGuid(), token);
        await fixture.Rules.Save(BinRule(bin, 410, 50, 20) with { MixParts = false, SkuLimit = 1 },
            Guid.NewGuid(), token);
        await new LocationCapacities(fixture.Db).Save(new LocationCapacityCommand
        {
            CommandId = Guid.NewGuid(), LocationId = bin.Id, ExpectedRevision = bin.Revision,
            PieceLimit = 2, Reason = "Room for two counted items"
        }, Guid.NewGuid(), token);
        var intake = await fixture.Draft(source, bin, 2);
        var stock = await fixture.Add(intake with { SetContents = new(true, true) });
        var parts = new StockPartOuts(fixture.Db);
        var selection = new StockPartOutBinRequest(stock.PlacementId, stock.PurchaseRevision, 2,
            component.EntityId, component.Revision, 1, []);
        var retained = new StockPartOutBinOutput(bin.Id, component.EntityId, component.Revision, 1);
        var complete = selection with { Assigned = [retained] };

        // One source set left behind would share a single-SKU bin with the rails.
        var partiallyConsumed = await parts.SuggestBins(selection with { Quantity = 1 }, token);
        Assert.DoesNotContain(partiallyConsumed.Bins, row => row.Location.Id == bin.Id);
        var measured = Assert.Single((await parts.SuggestBins(complete, token)).Bins, row => row.Location.Id == bin.Id);
        Assert.True(Assert.IsType<StorageCheck>(measured.Fit).Verified);
        var tooMany = await parts.SuggestBins(complete with { Assigned = [retained with { Quantity = 2 }] }, token);
        Assert.DoesNotContain(tooMany.Bins, row => row.Location.Id == bin.Id);
        Assert.Equal(2L, await fixture.PhysicalQuantity(bin));
        var before = await parts.Review(stock.PlacementId, 2, null, 25, token);
        Assert.Equal(stock.PurchaseRevision, before.PurchaseRevision);
        Assert.Equal(2, before.AvailableQuantity);
        Assert.Empty(before.PartOuts);

        var posted = await parts.Save(new StockPartOutCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = stock.PurchaseId, ExpectedRevision = stock.PurchaseRevision,
            SourcePositionId = stock.PlacementId, SourceLocationId = bin.Id, ConfirmedSourceLocationCode = bin.Code,
            SourceCatalogId = source.EntityId, SourceCatalogRevision = source.Revision, Quantity = 2,
            Reason = "Counted both sets and retained one rail for inspection",
            Outputs = [
                new(Guid.NewGuid(), component.EntityId, component.Revision, bin.Id, bin.Code, 1, 20, "stock"),
                new(Guid.NewGuid(), component.EntityId, component.Revision, bin.Id, bin.Code, 1, 20, "retained")
            ],
            ResidualItemCostMinor = 0, PhysicalResiduals = []
        }, Guid.NewGuid(), token);
        var evidence = await parts.Evidence(stock.PlacementId, posted.EntityId, null, null, 25, null, 25, token);
        Assert.Equal(2, evidence.Outputs.Count);
        Assert.NotNull(Assert.Single(evidence.Outputs, row => row.Disposition == "retained").QuarantineId);
        Assert.Equal(2L, await fixture.PhysicalQuantity(bin));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PartOutSuggestionsPermitANetReductionInAnAlreadyOverCapacityBin()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var token = fixture.Token;
        var assembly = await fixture.Catalog("Fictional rail assembly");
        var component = await fixture.Catalog("Fictional track section");
        var bin = await fixture.Bin("Track components");
        foreach (var item in new[] { assembly, component })
            await fixture.Rules.Save(ItemRule(item, 550, 20, 10), Guid.NewGuid(), token);
        await fixture.Rules.Save(BinRule(bin, 560, 90, 35), Guid.NewGuid(), token);
        var stock = await fixture.Add(await fixture.Draft(assembly, bin, 3));
        await fixture.Add(await fixture.Draft(component, bin, 2));
        await new LocationCapacities(fixture.Db).Save(new LocationCapacityCommand
        {
            CommandId = Guid.NewGuid(), LocationId = bin.Id, ExpectedRevision = bin.Revision,
            PieceLimit = 2, Reason = "Reduce future intake into this drawer"
        }, Guid.NewGuid(), token);
        var parts = new StockPartOuts(fixture.Db);
        var selection = new StockPartOutBinRequest(stock.PlacementId, stock.PurchaseRevision, 3,
            component.EntityId, component.Revision, 2, []);

        // The two existing track sections stay. Five to four is allowed under the lowered piece limit.
        Assert.Contains((await parts.SuggestBins(selection, token)).Bins, row => row.Location.Id == bin.Id);
        Assert.DoesNotContain((await parts.SuggestBins(selection with { Incoming = 4 }, token)).Bins, row => row.Location.Id == bin.Id);
        Assert.Equal(5L, await fixture.PhysicalQuantity(bin));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PartOutSuggestionsCheckSiblingColorAndRecheckLockedDestinations()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var token = fixture.Token;
        var source = await fixture.Catalog("Fictional source assembly");
        var number = Guid.NewGuid().ToString("N");
        var blue = await fixture.Catalog("Fictional blue beam", number, color: 7);
        var red = await fixture.Catalog("Fictional red beam", number, color: 5);
        var sourceBin = await fixture.Bin("Assembly intake");
        var sorted = await fixture.Bin("One color per tray");
        var spare = await fixture.Bin("Second tray");
        var stock = await fixture.Add(await fixture.Draft(source, sourceBin, 1));
        foreach (var item in new[] { red, blue })
            await fixture.Rules.Save(ItemRule(item, 455, 20, 10), Guid.NewGuid(), token);
        foreach (var destination in new[] { sorted, spare })
            await fixture.Rules.Save(BinRule(destination, 460, 50, 20) with { MixColors = false }, Guid.NewGuid(), token);
        var parts = new StockPartOuts(fixture.Db);
        var selection = new StockPartOutBinRequest(stock.PlacementId, stock.PurchaseRevision, 1,
            blue.EntityId, blue.Revision, 1, []);
        var before = await parts.SuggestBins(selection, token);
        Assert.Contains(before.Bins, row => row.Location.Id == sorted.Id);
        Assert.Contains(before.Bins, row => row.Location.Id == spare.Id);
        var redInSorted = new StockPartOutBinOutput(sorted.Id, red.EntityId, red.Revision, 1);
        var mixed = await parts.SuggestBins(selection with { Assigned = [redInSorted] }, token);
        Assert.DoesNotContain(mixed.Bins, row => row.Location.Id == sorted.Id);
        Assert.Contains(mixed.Bins, row => row.Location.Id == spare.Id);

        await new BinLocks(fixture.Db).Save(new BinLockCommand
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = 0, LocationId = sorted.Id,
            CatalogId = blue.EntityId, CatalogRevision = blue.Revision
        }, Guid.NewGuid(), token);
        // Even choosing the spare for blue cannot make the fixed red sibling legal.
        Assert.Empty((await parts.SuggestBins(selection with { Assigned = [redInSorted] }, token)).Bins);
        var redOnly = await parts.SuggestBins(selection with { CatalogId = red.EntityId, CatalogRevision = red.Revision }, token);
        Assert.DoesNotContain(redOnly.Bins, row => row.Location.Id == sorted.Id);
        Assert.Contains(redOnly.Bins, row => row.Location.Id == spare.Id);
        Assert.Equal((0L, 0L), (await fixture.PhysicalQuantity(sorted), await fixture.PhysicalQuantity(spare)));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PartOutSuggestionsRecheckPurchaseAvailabilityAndEveryOutputRevision()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var token = fixture.Token;
        var source = await fixture.Catalog("Fictional source");
        var selected = await fixture.Catalog("Fictional wheel");
        var sibling = await fixture.Catalog("Fictional axle");
        var bin = await fixture.Bin("Assembly stock");
        var destination = await fixture.Bin("Sorted components");
        var stock = await fixture.Add(await fixture.Draft(source, bin, 2));
        var parts = new StockPartOuts(fixture.Db);
        var selection = new StockPartOutBinRequest(stock.PlacementId, stock.PurchaseRevision, 2,
            selected.EntityId, selected.Revision, 1, []);
        Assert.NotEmpty((await parts.SuggestBins(selection, token)).Bins);
        var held = await new BuildHolds(fixture.Db).Save(new StockHoldCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = stock.PurchaseId, ExpectedRevision = stock.PurchaseRevision,
            PositionId = stock.PlacementId, LocationId = bin.Id, ConfirmedLocationCode = bin.Code,
            Quantity = 1, Purpose = "Assembly inspection", Reason = "Reserve one intact assembly"
        }, Guid.NewGuid(), token);
        async Task Conflict(StockPartOutBinRequest input, string code)
        {
            var fault = await Assert.ThrowsAsync<Fault>(() => parts.SuggestBins(input, token));
            Assert.Equal((409, code), (fault.Status, fault.Code));
        }
        await Conflict(selection, "revision_conflict");
        var current = selection with { ExpectedRevision = held.Revision };
        await Conflict(current, "part_out_amount");
        current = current with { Quantity = 1 };
        Assert.NotEmpty((await parts.SuggestBins(current, token)).Bins);

        await fixture.Catalog("Reidentified axle", previous: sibling);
        await Conflict(current with { Assigned = [new(destination.Id, sibling.EntityId, sibling.Revision, 1)] },
            "part_out_catalog");
        await fixture.Catalog("Reidentified wheel", previous: selected);
        await Conflict(current, "part_out_catalog");
        var review = await parts.Review(stock.PlacementId, 1, null, 25, token);
        Assert.Equal((held.Revision, 1, 1), (review.PurchaseRevision, review.HeldQuantity, review.AvailableQuantity));
        Assert.Empty(review.PartOuts);
    }
}
