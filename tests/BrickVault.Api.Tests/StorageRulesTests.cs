using System.Net;
using System.Text.Json;
using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class StorageRulesTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task GuidanceUsesRotationQuantityAndCurrentPackingPolicy()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Long brick");
        var a = await fixture.Bin("A");
        var b = await fixture.Bin("B");
        var f = await fixture.Bin("F");
        var dimensions = ItemRule(item, 60, 20, 10);
        var measurement = await fixture.Rules.Save(dimensions, Guid.NewGuid(), fixture.Token);
        Assert.Equal(measurement, await fixture.Rules.Save(dimensions, Guid.NewGuid(), fixture.Token));
        await RejectSql("storage_rule_stale", () => fixture.Rules.Save(dimensions with
        {
            CommandId = Guid.NewGuid(), LengthMm = 62
        }, Guid.NewGuid(), fixture.Token));

        await fixture.Rules.Save(BinRule(a, 20, 20, 20), Guid.NewGuid(), fixture.Token);
        var bRule = BinRule(b, 25, 65, 20) with { Cabinet = b.Code, Drawer = 2, Slot = 3, SortOrder = 4 };
        var savedBin = await fixture.Rules.Save(bRule, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(BinRule(f, 80, 65, 40), Guid.NewGuid(), fixture.Token);
        var limits = new LocationCapacities(fixture.Db);
        foreach (var (bin, limit) in new[] { (a, 60), (b, 40), (f, 20) })
        {
            await limits.Save(new LocationCapacityCommand
            {
                CommandId = Guid.NewGuid(), LocationId = bin.Id, ExpectedRevision = bin.Revision,
                PieceLimit = limit, Reason = "Fictional measured piece capacity"
            }, Guid.NewGuid(), fixture.Token);
        }

        var snapshot = await fixture.Rules.Snapshot(fixture.Token);
        Assert.Equal(measurement.Result, Assert.Single(snapshot.Items, row => row.CatalogId == item.EntityId));
        Assert.Equal(savedBin.Result, Assert.Single(snapshot.Bins, row => row.LocationId == b.Id));
        var policy = snapshot.Policy;
        Assert.Equal((5, true, true, true, true, 90, "loose"),
            (policy.ResultCount, policy.Consolidate, policy.MixParts, policy.MixColors, policy.MixConditions,
                policy.MaxFillPercent, policy.PackingMode));

        var unknown = await fixture.Bin("Unmeasured");
        var unknownFit = await fixture.Check(unknown, item, 1);
        Assert.True(unknownFit.Allowed);
        Assert.False(unknownFit.Verified);
        Assert.Null(unknownFit.ProjectedFill);

        Assert.False((await fixture.Check(a, item, 1)).Allowed);
        var rotated = await fixture.Check(b, item, 1);
        Assert.True(rotated.Allowed);
        Assert.True(rotated.Verified);
        Assert.NotNull(rotated.ProjectedFill);
        Assert.False((await fixture.Check(b, item, 2)).Allowed);
        Assert.True((await fixture.Check(f, item, 4)).Allowed);

        async Task<Guid[]> SuggestedMeasuredBins(int quantity)
        {
            var suggestions = await fixture.Receiving.SuggestAddPartBins(item.EntityId, item.Revision, quantity, 25,
                fixture.Token, includeFit: true);
            var selected = suggestions.Bins.Where(row => row.Location.Id == a.Id || row.Location.Id == b.Id || row.Location.Id == f.Id);
            return selected.Select(row =>
            {
                var fit = Assert.IsType<StorageCheck>(row.Fit);
                Assert.True(fit.Allowed);
                Assert.True(fit.Verified);
                return row.Location.Id;
            }).Order().ToArray();
        }

        Assert.Equal(new[] { b.Id, f.Id }.Order().ToArray(), await SuggestedMeasuredBins(1));
        Assert.Equal(new[] { f.Id }, await SuggestedMeasuredBins(2));
        Assert.Equal(new[] { f.Id }, await SuggestedMeasuredBins(4));
        var legacy = await fixture.Receiving.SuggestAddPartBins(item.EntityId, item.Revision, 1, 25, fixture.Token);
        Assert.All(legacy.Bins, row => Assert.False(JsonSerializer.SerializeToElement(row, Wire.Json).TryGetProperty("fit", out _)));

        var stacked = new StoragePolicyCommand
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = policy.Version, ResultCount = policy.ResultCount,
            Consolidate = policy.Consolidate, MixParts = policy.MixParts, MixColors = policy.MixColors,
            MixConditions = policy.MixConditions, MaxFillPercent = policy.MaxFillPercent, PackingMode = "stacked"
        };
        var changed = await fixture.Rules.Save(stacked, Guid.NewGuid(), fixture.Token);
        try
        {
            Assert.Equal(changed, await fixture.Rules.Save(stacked, Guid.NewGuid(), fixture.Token));
            await RejectSql("storage_rule_stale", () => fixture.Rules.Save(stacked with
            {
                CommandId = Guid.NewGuid()
            }, Guid.NewGuid(), fixture.Token));
            Assert.True((await fixture.Check(b, item, 2)).Allowed);
            Assert.False((await fixture.Check(b, item, 4)).Allowed);
            Assert.Equal(new[] { b.Id, f.Id }.Order().ToArray(), await SuggestedMeasuredBins(2));
        }
        finally
        {
            await fixture.Rules.Save(stacked with
            {
                CommandId = Guid.NewGuid(), ExpectedVersion = changed.Result.Version, PackingMode = policy.PackingMode
            }, Guid.NewGuid(), fixture.Token);
        }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task AddPartRechecksDimensionsAndSerializesIndependentPurchases()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Long brick");
        var bin = await fixture.Bin("Race");
        await fixture.Rules.Save(ItemRule(item, 60, 20, 10), Guid.NewGuid(), fixture.Token);
        var rule = BinRule(bin, 25, 65, 20);
        var open = await fixture.Rules.Save(rule, Guid.NewGuid(), fixture.Token);
        var first = await fixture.Draft(item, bin, 1);
        var second = await fixture.Draft(item, bin, 1);
        Assert.True((await fixture.Check(bin, item, 1)).Allowed);

        var closed = await fixture.Rules.Save(rule with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = open.Result.Version, WidthMm = 25
        }, Guid.NewGuid(), fixture.Token);
        await RejectSql("storage_fit_conflict", () => fixture.Add(first));
        Assert.Equal(0L, await fixture.PhysicalQuantity(bin));
        await fixture.AssertNoIntake(first);

        await fixture.Rules.Save(rule with { CommandId = Guid.NewGuid(), ExpectedVersion = closed.Result.Version },
            Guid.NewGuid(), fixture.Token);
        Assert.True((await fixture.Check(bin, item, 1)).Allowed);

        async Task<(AddPartCommand Command, AddPartReceipt? Receipt, string? Error)> Submit(AddPartCommand command)
        {
            try { return (command, await fixture.Add(command), null); }
            catch (PostgresException error) { return (command, null, error.ConstraintName); }
            catch (Fault error) { return (command, null, error.Code); }
        }

        var results = await Task.WhenAll(Submit(first), Submit(second));
        var winner = Assert.Single(results, result => result.Receipt is not null);
        var loser = Assert.Single(results, result => result.Receipt is null);
        Assert.Equal("storage_fit_conflict", loser.Error);
        Assert.Equal(1L, await fixture.PhysicalQuantity(bin));
        Assert.False((await fixture.Check(bin, item, 1)).Allowed);
        await fixture.AssertNoIntake(loser.Command);
        Assert.Equal(winner.Receipt, await fixture.Add(winner.Command));
        Assert.Equal(winner.Receipt, await fixture.Receiving.AddPartReceiptFor(winner.Command.CommandId, fixture.Token));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task TransfersRecheckMixingAndDistinctSkuLimitsWithoutLosingSourceStock()
    {
        await using var fixture = Fixture.Create();
        var itemNumber = Guid.NewGuid().ToString("N");
        var blue = await fixture.Catalog("Blue brick", itemNumber, color: 7);
        var red = await fixture.Catalog("Red brick", itemNumber, color: 5);
        var source = await fixture.Bin("Transfer source");
        var destination = await fixture.Bin("Transfer destination");
        var rule = BinRule(destination) with { MixColors = false, SkuLimit = 2 };
        var savedRule = await fixture.Rules.Save(rule, Guid.NewGuid(), fixture.Token);
        var stock = await fixture.Add(await fixture.Draft(blue, source, 2));
        Assert.True((await fixture.Check(destination, blue, 1)).Allowed);
        await fixture.Add(await fixture.Draft(red, destination, 3));
        Assert.True((await fixture.Check(destination, red, 1)).Allowed);
        var command = new TransferCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = stock.PurchaseRevision, PurchaseId = stock.PurchaseId,
            SourcePlacementId = stock.PlacementId, SourceLocationId = source.Id, ConfirmedSourceLocationCode = source.Code,
            DestinationLocationId = destination.Id, ConfirmedDestinationLocationCode = destination.Code,
            Quantity = 1, Reason = "Fictional transfer across bins", Backing = []
        };
        var transfers = new Transfers(fixture.Db);
        Task<Receipt> Transfer() => transfers.Save(command, Guid.NewGuid(), fixture.Token);

        Assert.False((await fixture.Check(destination, blue, 1)).Allowed);
        await RejectSql("storage_fit_conflict", Transfer);
        Assert.Equal((2L, 3L), (await fixture.PhysicalQuantity(source), await fixture.PhysicalQuantity(destination)));
        Assert.Equal(stock.PurchaseRevision, (await fixture.Purchase(stock.PurchaseId)).Revision);

        var allowMix = rule with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = savedRule.Result.Version, MixColors = true, SkuLimit = 1
        };
        var mixed = await fixture.Rules.Save(allowMix, Guid.NewGuid(), fixture.Token);
        Assert.False((await fixture.Check(destination, blue, 1)).Allowed);
        await RejectSql("storage_fit_conflict", Transfer);

        await fixture.Rules.Save(allowMix with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = mixed.Result.Version, SkuLimit = 2
        }, Guid.NewGuid(), fixture.Token);
        Assert.True((await fixture.Check(destination, blue, 1)).Allowed);
        var moved = await Transfer();
        Assert.Equal(moved, await Transfer());
        Assert.Equal((1L, 4L), (await fixture.PhysicalQuantity(source), await fixture.PhysicalQuantity(destination)));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task SameBinPartOutEvaluatesCombinedOutputsAfterConsumingTheSource()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var parent = await fixture.Catalog("Source brick");
        var child = await fixture.Catalog("Output plate");
        var bin = await fixture.Bin("Part out");
        await fixture.Rules.Save(ItemRule(parent, 20, 20, 20), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(child, 20, 20, 10), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(BinRule(bin, 25, 25, 25) with { MixParts = false, SkuLimit = 1 },
            Guid.NewGuid(), fixture.Token);
        var stock = await fixture.Add(await fixture.Draft(parent, bin, 1));
        Assert.False((await fixture.Check(bin, child, 1)).Allowed);
        var oversized = new StockPartOutCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = stock.PurchaseId, ExpectedRevision = stock.PurchaseRevision,
            SourcePositionId = stock.PlacementId, SourceLocationId = bin.Id, ConfirmedSourceLocationCode = bin.Code,
            SourceCatalogId = parent.EntityId, SourceCatalogRevision = parent.Revision, Quantity = 1,
            Reason = "Fictional transformation in the same bin", ResidualItemCostMinor = 0, PhysicalResiduals = [],
            Outputs =
            [
                new(Guid.NewGuid(), child.EntityId, child.Revision, bin.Id, bin.Code, 1, 7, "stock"),
                new(Guid.NewGuid(), child.EntityId, child.Revision, bin.Id, bin.Code, 2, 13, "retained")
            ]
        };
        var partOuts = new StockPartOuts(fixture.Db);
        await RejectSql("storage_fit_conflict", () => partOuts.Save(oversized, Guid.NewGuid(), fixture.Token));
        Assert.Equal(1L, await fixture.PhysicalQuantity(bin));
        var unchanged = await partOuts.Review(stock.PlacementId, 1, null, 25, fixture.Token);
        Assert.Equal(stock.PurchaseRevision, unchanged.PurchaseRevision);
        Assert.Empty(unchanged.PartOuts);

        var fits = oversized with { Outputs = [oversized.Outputs[0], oversized.Outputs[1] with { Quantity = 1 }] };
        var saved = await partOuts.Save(fits, Guid.NewGuid(), fixture.Token);
        Assert.Equal(saved, await partOuts.Save(fits, Guid.NewGuid(), fixture.Token));
        Assert.Equal(2L, await fixture.PhysicalQuantity(bin));
        var evidence = await partOuts.Evidence(stock.PlacementId, saved.EntityId, null, null, 25, null, 25, fixture.Token);
        Assert.Equal(20m, evidence.SourceItemCostMinor);
        Assert.Equal(20m, evidence.Outputs.Sum(row => row.ItemCostMinor));
        Assert.All(evidence.Outputs, row => Assert.Equal(child.EntityId, row.RecordedCatalog.Id));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task CabinetPreferenceFollowsSamePartAndNeverOverridesARestriction()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Plates in a drawer");
        var a = await fixture.Bin("Alternate drawer");
        var b = await fixture.Bin("Next drawer slot");
        var previous = await fixture.Bin("Existing stock");
        var cabinet = Guid.NewGuid().ToString("N");
        await fixture.Rules.Save(ItemRule(item, 20, 10, 5), Guid.NewGuid(), fixture.Token);
        StorageBinCommand Slot(LocationRow bin, string group, int slot) =>
            BinRule(bin, 50, 50, 20) with { Cabinet = group, Drawer = 1, Slot = slot };
        await fixture.Rules.Save(Slot(previous, cabinet, 1), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(Slot(a, a.Code, 2), Guid.NewGuid(), fixture.Token);
        var next = Slot(b, cabinet, 2);
        await fixture.Rules.Save(next, Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(item, previous, 1));
        var ranked = await fixture.Receiving.SuggestAddPartBins(item.EntityId, item.Revision, 1, 10,
            fixture.Token, includeFit: true);
        Assert.Equal(previous.Id, ranked.Bins[0].Location.Id);
        var alternative = await fixture.Receiving.SuggestAddPartBins(item.EntityId, item.Revision, 1, 1,
            fixture.Token, includeFit: true, excludeLocationId: previous.Id);
        var only = Assert.Single(alternative.Bins);
        Assert.Equal(b.Id, only.Location.Id);
        Assert.Contains("Next slot in the active cabinet.", only.Fit!.Reasons);
        var first = Assert.Single(ranked.Bins, row => row.Location.Id == b.Id).Fit!;
        var other = await fixture.Check(a, item, 1);
        Assert.True(first.Allowed && first.Verified);
        Assert.Equal(80, first.Score - other.Score);
        Assert.Contains("Next slot in the active cabinet.", first.Reasons);
        Assert.True((await fixture.Check(b, item, 1)).Allowed);
        await fixture.Rules.Save(next with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = 1, Condition = "used"
        }, Guid.NewGuid(), fixture.Token);
        Assert.False((await fixture.Check(b, item, 1)).Allowed);
        await RejectSql("storage_fit_conflict", async () => await fixture.Add(await fixture.Draft(item, b, 1)));
        Assert.Equal(0L, await fixture.PhysicalQuantity(b));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task UnmeasuredContentsCannotEarnAFitOrMaskKnownOverflow()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Measured");
        var other = await fixture.Catalog("Awaiting measurement");
        var bin = await fixture.Bin("Mixed measured stock");
        await fixture.Rules.Save(BinRule(bin, 25, 65, 20), Guid.NewGuid(), fixture.Token);
        var rule = ItemRule(item, 60, 20, 10);
        var invalid = await Assert.ThrowsAsync<Fault>(() => fixture.Rules.Save(
            rule with { WidthMm = null }, Guid.NewGuid(), fixture.Token));
        Assert.Equal(400, invalid.Status);
        await fixture.Rules.Save(rule, Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(other, bin, 1));
        var partial = await fixture.Check(bin, item, 1);
        Assert.True(partial.Allowed);
        Assert.False(partial.Verified);
        Assert.Null(partial.ProjectedFill);
        Assert.False((await fixture.Check(bin, item, 2)).Allowed);
        await fixture.Rules.Save(ItemRule(other, 1, 1, 1), Guid.NewGuid(), fixture.Token);
        var mixed = await fixture.Check(bin, item, 1);
        Assert.True(mixed.Allowed);
        Assert.NotNull(mixed.ProjectedFill);
        Assert.False(mixed.Verified);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task PermittedOrientationsApplyToSinglePiecesAndTheWholeGrid()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Long plate");
        var bin = await fixture.Bin("Tall drawer");
        var rule = ItemRule(item, 60, 20, 10);
        await fixture.Rules.Save(rule, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(BinRule(bin, 30, 20, 65) with { SeparateSpace = true }, Guid.NewGuid(), fixture.Token);
        Assert.False((await fixture.Check(bin, item, 1)).Allowed);
        await fixture.Rules.Save(rule with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = 1, KeepUpright = false
        }, Guid.NewGuid(), fixture.Token);
        Assert.True((await fixture.Check(bin, item, 1)).Allowed);
        await fixture.Add(await fixture.Draft(item, bin, 1));
        Assert.False((await fixture.Check(bin, item, 1)).Allowed);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ANameCorrectionDoesNotChangeThePhysicalSku()
    {
        await using var fixture = Fixture.Create();
        string number = Guid.NewGuid().ToString("N");
        var item = await fixture.Catalog("First display name", number);
        var bin = await fixture.Bin("Single identity");
        await fixture.Rules.Save(BinRule(bin, 40, 40, 40) with
        {
            MixParts = false, MixColors = false, MixConditions = false, SkuLimit = 1, StorageType = "part"
        }, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(item, 10, 10, 10), Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(item, bin, 1));
        var renamed = await fixture.Catalog("Corrected display name", number, previous: item);
        var before = await fixture.Check(bin, renamed, 1);
        Assert.True(before.Allowed);
        Assert.False(before.Verified);
        await fixture.Rules.Save(ItemRule(renamed, 10, 10, 10) with { ExpectedVersion = 1 }, Guid.NewGuid(), fixture.Token);
        Assert.True((await fixture.Check(bin, renamed, 1)).Verified);
        await fixture.Add(await fixture.Draft(renamed, bin, 1));
        Assert.True((await fixture.Check(bin, item, 1)).Allowed);
        var different = await fixture.Catalog("Different color", number, color: 7, previous: renamed);
        Assert.False((await fixture.Check(bin, different, 1)).Allowed);
        Assert.Equal(2L, await fixture.PhysicalQuantity(bin));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MixedOrientationRequiresInspectionInsteadOfAFalseRejection()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Pinwheel shapes");
        var bin = await fixture.Bin("Square tray");
        await fixture.Rules.Save(BinRule(bin, 10, 10, 11), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(item, 6, 4, 10) with { LoosePercent = 100 }, Guid.NewGuid(), fixture.Token);
        var result = await fixture.Check(bin, item, 4);
        Assert.True(result.Allowed);
        Assert.False(result.Verified);
        Assert.Contains(result.Reasons, reason => reason.Contains("mixed orientations", StringComparison.Ordinal));
        Assert.False((await fixture.Check(bin, item, 5)).Allowed);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MeasuredVolumeDoesNotProveTwoDifferentShapesFitTogether()
    {
        await using var fixture = Fixture.Create();
        var first = await fixture.Catalog("Cube one");
        var second = await fixture.Catalog("Cube two");
        var bin = await fixture.Bin("Mixed shapes");
        await fixture.Rules.Save(BinRule(bin, 100, 100, 100), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(first, 60, 60, 60) with { LoosePercent = 100 }, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(second, 70, 70, 70) with { LoosePercent = 100 }, Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(first, bin, 1));
        var nested = await fixture.Check(bin, second, 1);
        Assert.True(nested.Allowed);
        Assert.False(nested.Verified);
        await fixture.Rules.Save(BinRule(bin, 100, 100, 100) with { ExpectedVersion = 1, SeparateSpace = true },
            Guid.NewGuid(), fixture.Token);
        var result = await fixture.Check(bin, second, 1);
        Assert.Equal(55.9m, result.ProjectedFill);
        Assert.False(result.Allowed);
        Assert.False(result.Verified);
        await RejectSql("storage_fit_conflict", async () => await fixture.Add(await fixture.Draft(second, bin, 1)));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task NestingNeedsHandCheckUnlessEachPieceRequiresSeparateSpace()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Tapered cup");
        var bin = await fixture.Bin("Nesting tray");
        var rule = BinRule(bin, 100, 100, 100);
        await fixture.Rules.Save(rule, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(ItemRule(item, 60, 60, 60), Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(item, bin, 1));
        var fit = await fixture.Check(bin, item, 1);
        Assert.True(fit.Allowed);
        Assert.False(fit.Verified);
        Assert.Equal(33.23m, fit.CurrentFill);
        Assert.Equal(66.46m, fit.ProjectedFill);
        Assert.Contains(fit.Reasons, r => r.Contains("nest", StringComparison.Ordinal));
        var draft = await fixture.Draft(item, bin, 1);
        await fixture.Rules.Save(rule with { CommandId = Guid.NewGuid(), ExpectedVersion = 1, SeparateSpace = true },
            Guid.NewGuid(), fixture.Token);
        Assert.False((await fixture.Check(bin, item, 1)).Allowed);
        await RejectSql("storage_fit_conflict", () => fixture.Add(draft));
        await fixture.AssertNoIntake(draft);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MeasurementToleranceNeverConfirmsClearanceAndExtremeRejectionIsReadable()
    {
        await using var fixture = Fixture.Create();
        var bin = await fixture.Bin("Clearance test");
        await fixture.Rules.Save(BinRule(bin, 20, 10, 10), Guid.NewGuid(), fixture.Token);
        foreach (var excess in new[] { 0m, 0.01m, 0.40m, 0.50m, 0.51m })
        {
            var item = await fixture.Catalog("Clearance strip");
            await fixture.Rules.Save(ItemRule(item, 20 + excess, 5, 5), Guid.NewGuid(), fixture.Token);
            var fit = await fixture.Check(bin, item, 1);
            Assert.Equal(excess <= 0.5m, fit.Allowed);
            Assert.Equal(excess == 0m, fit.Verified);
            if (excess is > 0 and <= 0.50m)
                Assert.Contains(fit.Reasons, r => r.Contains("tolerance", StringComparison.Ordinal));
            if (excess > 0.50m)
                await RejectSql("storage_fit_conflict", async () => await fixture.Add(await fixture.Draft(item, bin, 1)));
        }
        var tall = await fixture.Catalog("Upright only");
        await fixture.Rules.Save(ItemRule(tall, 5, 5, 10.40m), Guid.NewGuid(), fixture.Token);
        var upright = await fixture.Check(bin, tall, 1);
        Assert.True(upright.Allowed);
        Assert.False(upright.Verified);
        var tiny = await fixture.Bin("Minimum dimensions");
        await fixture.Rules.Save(BinRule(tiny, 0.01m, 0.01m, 0.01m), Guid.NewGuid(), fixture.Token);
        var giant = await fixture.Catalog("Maximum dimensions");
        await fixture.Rules.Save(ItemRule(giant, 100000, 100000, 100000) with { LoosePercent = 1 },
            Guid.NewGuid(), fixture.Token);
        var denied = await fixture.Check(tiny, giant, 1000000);
        Assert.False(denied.Allowed);
        Assert.Null(denied.ProjectedFill);
        Assert.Contains(denied.Reasons, reason => reason.Contains("fill limit", StringComparison.Ordinal));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task RankingRewardsExactStockAndNearbyColorsAndDemotesExcessSpace()
    {
        await using var fixture = Fixture.Create();
        var number = Guid.NewGuid().ToString("N");
        var red = await fixture.Catalog("Red cube", number, 5);
        var blue = await fixture.Catalog("Blue cube", number, 7);
        var bin = await fixture.Bin("Color drawer");
        var large = await fixture.Bin("Excess space");
        foreach (var cube in new[] { red, blue })
            await fixture.Rules.Save(ItemRule(cube, 10, 10, 10) with { LoosePercent = 100 }, Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(BinRule(bin, 20, 20, 10), Guid.NewGuid(), fixture.Token);
        await fixture.Rules.Save(BinRule(large, 100, 100, 100), Guid.NewGuid(), fixture.Token);
        await fixture.Add(await fixture.Draft(red, bin, 1));
        var exact = await fixture.Check(bin, red, 1);
        var neighbor = await fixture.Check(bin, blue, 1);
        Assert.Equal(535, exact.Score);
        Assert.Equal(55, neighbor.Score);
        Assert.Equal(25m, exact.CurrentFill);
        Assert.Equal(50m, exact.ProjectedFill);
        var spare = await fixture.Check(large, red, 1);
        Assert.True(spare.Allowed);
        Assert.Equal(0, spare.Score);
        Assert.Contains(spare.Reasons, r => r.Contains("Oversized", StringComparison.Ordinal));
        var page = await fixture.Receiving.SuggestAddPartBins(red.EntityId, red.Revision, 1, 10,
            fixture.Token, includeFit: true);
        Assert.Equal(bin.Id, page.Bins[0].Location.Id);
        Assert.DoesNotContain(page.Bins, row => row.Location.Id == large.Id);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task GroupingLocationsAndPlaceholderLabelsAreNeverOffered()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Wide block");
        await fixture.Rules.Save(ItemRule(item, 150, 50, 50), Guid.NewGuid(), fixture.Token);
        var container = await fixture.Bin("Training cabinet");
        await fixture.Rules.Save(BinRule(container, 160, 75, 75) with { StorageType = "container" },
            Guid.NewGuid(), fixture.Token);
        var excluded = new List<Guid> { container.Id };
        foreach (var name in new[] { "Unassigned", "Test SmK-08", "Outer smoke-BIN-99" })
        {
            var placeholder = await fixture.Bin(name);
            await fixture.Rules.Save(BinRule(placeholder, 160, 75, 75), Guid.NewGuid(), fixture.Token);
            excluded.Add(placeholder.Id);
        }
        var valid = await fixture.Bin("Training drawer");
        await fixture.Rules.Save(BinRule(valid, 160, 75, 75), Guid.NewGuid(), fixture.Token);
        var result = await fixture.Receiving.SuggestAddPartBins(item.EntityId, item.Revision, 1, 10,
            fixture.Token, includeFit: true);
        Assert.Contains(result.Bins, row => row.Location.Id == valid.Id);
        Assert.DoesNotContain(result.Bins, row => excluded.Contains(row.Location.Id));
        Assert.False((await fixture.Check(container, item, 1)).Allowed);
        await RejectSql("storage_fit_conflict", async () => await fixture.Add(await fixture.Draft(item, container, 1)));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OccupancyValuesSplitHeldAndQuarantinedPiecesOnceUsingTheSharedPackingMode()
    {
        await using var fixture = Fixture.Create();
        var item = await fixture.Catalog("Measured cube");
        var source = await fixture.Bin("Measured source");
        var target = await fixture.Bin("Measured destination");
        var ct = fixture.Token;
        await fixture.Rules.Save(ItemRule(item, 10, 10, 10) with { LoosePercent = 50 }, Guid.NewGuid(), ct);
        foreach (var bin in new[] { source, target })
        {
            await fixture.Rules.Save(BinRule(bin, 40, 25, 20) with { StorageType = "part" }, Guid.NewGuid(), ct);
        }

        var receipt = await fixture.Add(await fixture.Draft(item, source, 5));
        var moved = await new Transfers(fixture.Db).Save(new TransferCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = receipt.PurchaseRevision, PurchaseId = receipt.PurchaseId,
            SourcePlacementId = receipt.PlacementId, SourceLocationId = source.Id, ConfirmedSourceLocationCode = source.Code,
            DestinationLocationId = target.Id, ConfirmedDestinationLocationCode = target.Code,
            Quantity = 2, Reason = "Fictional split receipt", Backing = []
        }, Guid.NewGuid(), ct);
        var hold = await new BuildHolds(fixture.Db).Save(new StockHoldCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = moved.Revision, PurchaseId = receipt.PurchaseId,
            PositionId = receipt.PlacementId, LocationId = source.Id, ConfirmedLocationCode = source.Code,
            Quantity = 1, Purpose = "Fictional build", Reason = "Set aside a piece"
        }, Guid.NewGuid(), ct);
        // The old client cannot represent this workspace. Keep this refusal
        // independently observable while transfer boundary tests read theirs.
        var legacy = await Assert.ThrowsAsync<Fault>(() => fixture.Receiving.LegacySnapshot(ct, priceScaleSupported: true));
        Assert.Equal(426, legacy.Status);
        Assert.Equal("receiving_client_upgrade_required", legacy.Code);
        Assert.Contains("build holds", legacy.Message);
        await new StockQuarantines(fixture.Db).Save(new StockQuarantineCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = hold.Revision, PurchaseId = receipt.PurchaseId,
            PositionId = receipt.PlacementId, LocationId = source.Id, ConfirmedLocationCode = source.Code,
            CatalogId = item.EntityId, CatalogRevision = item.Revision, Quantity = 1, Reason = "Inspect another piece"
        }, Guid.NewGuid(), ct);
        await fixture.Add(await fixture.Draft(item, source, 1));

        async Task CheckBins(string mode, int ceiling, double sourceMl, decimal sourceFill, double targetMl, decimal targetFill)
        {
            var read = await fixture.Rules.Occupancy(null, ct);
            Assert.Equal((mode, ceiling), (read.PackingMode, read.MaxFillPercent));
            var a = Assert.Single(read.Bins, row => row.Location.Id == source.Id);
            var b = Assert.Single(read.Bins, row => row.Location.Id == target.Id);
            Assert.Equal((4L, 1L, 0L, 0L, 0L), (a.Quantity, a.NewLots, a.UsedLots, a.UnknownLots, a.UnmeasuredQuantity));
            Assert.Equal((2L, 1L, 0L, 0L, 0L), (b.Quantity, b.NewLots, b.UsedLots, b.UnknownLots, b.UnmeasuredQuantity));
            Assert.Equal(sourceMl, a.KnownMl);
            Assert.Equal(targetMl, b.KnownMl);
            Assert.Equal((20m, sourceFill), (a.CapacityMl, a.FillPercent));
            Assert.Equal((20m, targetFill), (b.CapacityMl, b.FillPercent));
        }

        var policy = (await fixture.Rules.Snapshot(ct)).Policy;
        await CheckBins("loose", policy.MaxFillPercent, 8, 40, 4, 20);
        var stacked = new StoragePolicyCommand
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = policy.Version, ResultCount = policy.ResultCount,
            Consolidate = policy.Consolidate, MixParts = policy.MixParts, MixColors = policy.MixColors,
            MixConditions = policy.MixConditions, MaxFillPercent = 85, PackingMode = "stacked"
        };
        var saved = await fixture.Rules.Save(stacked, Guid.NewGuid(), ct);
        try
        {
            await CheckBins("stacked", 85, 4, 20, 2, 10);
        }
        finally
        {
            await fixture.Rules.Save(stacked with
            {
                CommandId = Guid.NewGuid(), ExpectedVersion = saved.Result.Version,
                MaxFillPercent = policy.MaxFillPercent, PackingMode = policy.PackingMode
            }, Guid.NewGuid(), ct);
        }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OccupancyReportsConditionLotsAndKnownVolumeWhenFillIsUnknown()
    {
        await using var fixture = Fixture.Create(partOut: true);
        var ct = fixture.Token;
        var measured = await fixture.Catalog("Measured new part");
        var used = await fixture.Catalog("Unmeasured used part", condition: "used");
        var unknown = await fixture.Catalog("Unidentified condition", condition: "unknown");
        var mixed = await fixture.Bin("Mixed drawer");
        var unmeasured = await fixture.Bin("Unmeasured drawer");
        var container = await fixture.Bin("Cabinet group");
        var archived = await fixture.Bin("Old drawer");
        await fixture.Rules.Save(ItemRule(measured, 10, 10, 10) with { LoosePercent = 50 }, Guid.NewGuid(), ct);
        await fixture.Rules.Save(BinRule(mixed, 40, 25, 20) with
        {
            Cabinet = container.Code, Drawer = 2, Slot = 3, SortOrder = 6, StorageType = "part"
        }, Guid.NewGuid(), ct);
        await fixture.Rules.Save(BinRule(container) with { StorageType = "container" }, Guid.NewGuid(), ct);
        var source = await fixture.Add(await fixture.Draft(measured, unmeasured, 2));
        await fixture.Add(await fixture.Draft(measured, mixed, 2));
        await fixture.Add(await fixture.Draft(used, mixed, 2));
        await new StockPartOuts(fixture.Db).Save(new StockPartOutCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, ExpectedRevision = source.PurchaseRevision,
            SourcePositionId = source.PlacementId, SourceLocationId = unmeasured.Id, ConfirmedSourceLocationCode = unmeasured.Code,
            SourceCatalogId = measured.EntityId, SourceCatalogRevision = measured.Revision, Quantity = 1,
            Reason = "Retain parts of uncertain condition", ResidualItemCostMinor = 0, PhysicalResiduals = [],
            Outputs = [new(Guid.NewGuid(), unknown.EntityId, unknown.Revision, mixed.Id, mixed.Code, 3, 20, "retained")]
        }, Guid.NewGuid(), ct);
        await new LocationRegistry(fixture.Db).Archive(new LocationArchiveCommand
        {
            CommandId = Guid.NewGuid(), LocationId = archived.Id, ExpectedRevision = archived.Revision,
            ConfirmedLabel = archived.Code, Reason = "Fictional drawer retired", ExpectedPhysicalQuantity = 0, ExpectedPositionCount = 0
        }, Guid.NewGuid(), ct);

        var all = await fixture.Rules.Occupancy(null, ct);
        Assert.All(all.Bins, row => Assert.Empty(row.LockChoices));
        var cabinet = Assert.Single(all.Bins, row => row.Location.Id == container.Id);
        Assert.Equal("container", cabinet.StorageType);
        Assert.Equal(0L, cabinet.Quantity);
        Assert.DoesNotContain(all.Bins, row => row.Location.Id == archived.Id);
        var noCapacity = Assert.Single(all.Bins, row => row.Location.Id == unmeasured.Id);
        Assert.Equal((1L, 0L, 2d), (noCapacity.Quantity, noCapacity.UnmeasuredQuantity, noCapacity.KnownMl));
        Assert.Null(noCapacity.CapacityMl);
        Assert.Null(noCapacity.FillPercent);

        var filtered = await fixture.Rules.Occupancy(mixed.Id, ct);
        var row = Assert.Single(filtered.Bins);
        Assert.Equal(mixed.Id, row.Location.Id);
        Assert.Equal((container.Code, (int?)2, (int?)3, 6, "part"), (row.Cabinet, row.Drawer, row.Slot, row.SortOrder, row.StorageType));
        Assert.Equal((7L, 1L, 1L, 1L, 5L), (row.Quantity, row.NewLots, row.UsedLots, row.UnknownLots, row.UnmeasuredQuantity));
        Assert.Equal(4d, row.KnownMl);
        Assert.Equal(20m, row.CapacityMl);
        Assert.Null(row.FillPercent);
        Assert.DoesNotContain(row.LockChoices, choice => choice.Part.CatalogId == unknown.EntityId);

        foreach (var unavailable in new[] { archived.Id, Guid.NewGuid() })
        {
            var error = await Assert.ThrowsAsync<Fault>(() => fixture.Rules.Occupancy(unavailable, ct));
            Assert.Equal(409, error.Status);
        }
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task OccupancyRanksPhysicalLockChoicesAcrossRevisionsAndConditionsWithoutRelabelingOldStock()
    {
        await using var fixture = Fixture.Create();
        var ct = fixture.Token;
        var bin = await fixture.Bin("Drawer for lock choice review");
        var number = Guid.NewGuid().ToString("N");
        var item = await fixture.Catalog("Original display name", number);
        await fixture.Add(await fixture.Draft(item, bin, 4));
        var renamed = await fixture.Catalog("Corrected display name", number, previous: item);
        await fixture.Add(await fixture.Draft(renamed, bin, 3));
        var used = await fixture.Catalog("Same part in used condition", number, condition: "used");
        var otherSource = await fixture.Catalog("Other source", number, source: "Second fictional catalog");
        var otherVariant = await fixture.Catalog("Other variant", number, variant: "b");
        var otherColor = await fixture.Catalog("Other color", number, color: 5);
        var oldNumber = Guid.NewGuid().ToString("N");
        var oldOnly = await fixture.Catalog("Old identity", oldNumber);
        foreach (var (catalog, quantity) in new[] { (used, 2), (otherSource, 5), (otherVariant, 3), (otherColor, 1), (oldOnly, 6) })
        {
            await fixture.Add(await fixture.Draft(catalog, bin, quantity));
        }

        var before = Assert.Single((await fixture.Rules.Occupancy(bin.Id, ct)).Bins);
        Assert.Equal((24L, 5L, 1L, 0L), (before.Quantity, before.NewLots, before.UsedLots, before.UnknownLots));
        Assert.Equal(new[] { 9L, 6L, 5L, 3L, 1L }, before.LockChoices.Select(choice => choice.Quantity).ToArray());
        var group = before.LockChoices.First();
        Assert.Contains(group.Part.CatalogId, new[] { renamed.EntityId, used.EntityId });
        Assert.Equal((number, 0, null), (group.Part.ItemNumber, group.Part.ColorId, group.Part.Variant));
        Assert.Equal(new[] { oldOnly.EntityId, otherSource.EntityId, otherVariant.EntityId, otherColor.EntityId },
            before.LockChoices.Skip(1).Select(choice => choice.Part.CatalogId).ToArray());

        var changedColor = await fixture.Catalog("Catalog color correction", number, color: 7, previous: renamed);
        var changedIdentity = await fixture.Catalog("Different identity", Guid.NewGuid().ToString("N"), previous: oldOnly, condition: "used");
        var after = Assert.Single((await fixture.Rules.Occupancy(bin.Id, ct)).Bins);
        Assert.Equal((before.Quantity, before.NewLots, before.UsedLots, before.UnknownLots),
            (after.Quantity, after.NewLots, after.UsedLots, after.UnknownLots));
        Assert.Equal(new[] { (used.EntityId, 9L), (otherSource.EntityId, 5L), (otherVariant.EntityId, 3L), (otherColor.EntityId, 1L) },
            after.LockChoices.Select(choice => (choice.Part.CatalogId, choice.Quantity)).ToArray());
        Assert.DoesNotContain(after.LockChoices, choice =>
            choice.Part.CatalogId == changedColor.EntityId || choice.Part.CatalogId == changedIdentity.EntityId);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task LockedPositionHistoryIsPagedByRecordedIdentityAndRechecksTheLock()
    {
        await using var fixture = Fixture.Create();
        var ct = fixture.Token;
        var home = await fixture.Bin("Home");
        var extra = await fixture.Bin("Overflow");
        var number = Guid.NewGuid().ToString("N");
        var item = await fixture.Catalog("Training part", number);
        var alternate = await fixture.Catalog("Other color", number, color: 1);
        await fixture.Add(await fixture.Draft(alternate, extra, 3));
        var stock = await fixture.Add(await fixture.Draft(item, home, 2));
        await new Transfers(fixture.Db).Save(new TransferCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = stock.PurchaseRevision, PurchaseId = stock.PurchaseId,
            SourcePlacementId = stock.PlacementId, SourceLocationId = home.Id, ConfirmedSourceLocationCode = home.Code,
            DestinationLocationId = extra.Id, ConfirmedDestinationLocationCode = extra.Code,
            Quantity = 2, Reason = "Move complete training receipt", Backing = []
        }, Guid.NewGuid(), ct);
        for (var i = 0; i < 24; i++) await fixture.Add(await fixture.Draft(item, extra, 1));
        var change = new BinLockCommand
        {
            ExpectedVersion = 0, LocationId = home.Id, CommandId = Guid.NewGuid(),
            CatalogId = item.EntityId, CatalogRevision = item.Revision
        };
        var locks = new BinLocks(fixture.Db);
        await locks.Save(change, Guid.NewGuid(), ct);
        await fixture.Catalog("Different color now", number, color: 2, previous: item);
        var first = await fixture.Rules.LockHistory(home.Id, 1, null, ct);
        Assert.Equal(0, first.Part.ColorId);
        Assert.Equal(25, first.Positions.Count);
        Assert.Equal(first.Positions[^1].PositionId, first.NextAfter);
        var last = await fixture.Rules.LockHistory(home.Id, 1, first.NextAfter, ct);
        Assert.Single(last.Positions);
        Assert.Null(last.NextAfter);
        var positions = first.Positions.Concat(last.Positions).ToList();
        Assert.Equal(26, positions.Select(p => p.PositionId).Distinct().Count());
        Assert.Equal(26L, positions.Sum(p => p.Remaining));
        Assert.Equal(0L, Assert.Single(positions, p => p.PositionId == stock.PlacementId).Remaining);
        await locks.Save(change with
        {
            ExpectedVersion = 1, CommandId = Guid.NewGuid(), CatalogId = null, CatalogRevision = null
        }, Guid.NewGuid(), ct);
        var stale = await Assert.ThrowsAsync<Fault>(() => fixture.Rules.LockHistory(home.Id, 1, first.NextAfter, ct));
        Assert.Equal(409, stale.Status);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ExplicitStorageTypeCombinationsAdmitOnlyTheirListedCatalogTypes()
    {
        await using var fixture = Fixture.Create();
        var ct = fixture.Token;
        var part = await fixture.Catalog("Fictional part");
        var figure = await fixture.Catalog("Fictional minifigure", color: null, itemType: "minifigure");
        var set = await fixture.Catalog("Fictional set", color: null, itemType: "set");
        var book = await fixture.Catalog("Fictional book", color: null, itemType: "book");
        var items = new[] { part, figure, set, book };
        var cases = new (string StorageType, Receipt[] Allowed)[]
        {
            ("part+minifigure", [part, figure]),
            ("part+set", [part, set]),
            ("minifigure+set", [figure, set]),
            ("part+minifigure+set", [part, figure, set]),
            ("part", [part]),
            ("minifigure", [figure]),
            ("set", [set]),
            ("any", items)
        };

        var bins = new Dictionary<string, LocationRow>();
        foreach (var (type, allowed) in cases)
        {
            var bin = await fixture.Bin(type);
            bins.Add(type, bin);
            var saved = await fixture.Rules.Save(BinRule(bin) with { StorageType = type }, Guid.NewGuid(), ct);
            Assert.Equal(type, saved.Result.StorageType);
            foreach (var item in items)
            {
                var fit = await fixture.Check(bin, item, 1);
                Assert.Equal(allowed.Contains(item), fit.Allowed);
            }
        }

        var explicitThree = bins["part+minifigure+set"];
        var unrestricted = bins["any"];
        var unrecordedRevision = part with { Revision = part.Revision + 1 };
        var restrictedUnknown = await fixture.Check(explicitThree, unrecordedRevision, 1);
        Assert.False(restrictedUnknown.Allowed);
        Assert.Contains(restrictedUnknown.Reasons, reason => reason.Contains("identity cannot be confirmed", StringComparison.Ordinal));
        var unrestrictedUnknown = await fixture.Check(unrestricted, unrecordedRevision, 1);
        Assert.True(unrestrictedUnknown.Allowed);
        Assert.False(unrestrictedUnknown.Verified);

        await fixture.Add(await fixture.Draft(part, explicitThree, 1));
        await fixture.Add(await fixture.Draft(figure, explicitThree, 1));
        await fixture.Add((await fixture.Draft(set, explicitThree, 1)) with { SetContents = new(true, true) });
        var rejectedBook = await fixture.Draft(book, explicitThree, 1);
        await RejectSql("storage_fit_conflict", () => fixture.Add(rejectedBook));
        await fixture.AssertNoIntake(rejectedBook);
        Assert.Equal(3L, await fixture.PhysicalQuantity(explicitThree));
        await fixture.Add(await fixture.Draft(book, unrestricted, 1));
        Assert.Equal(1L, await fixture.PhysicalQuantity(unrestricted));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task TransferRechecksTheCurrentCombinedStorageTypeBeforeCommittingStock()
    {
        await using var fixture = Fixture.Create();
        var ct = fixture.Token;
        var part = await fixture.Catalog("Fictional transfer part");
        var source = await fixture.Bin("Typed transfer source");
        var destination = await fixture.Bin("Typed transfer destination");
        var stock = await fixture.Add(await fixture.Draft(part, source, 2));
        var rule = BinRule(destination) with { StorageType = "part+set" };
        var first = await fixture.Rules.Save(rule, Guid.NewGuid(), ct);
        Assert.True((await fixture.Check(destination, part, 1)).Allowed);
        var changed = await fixture.Rules.Save(rule with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = first.Result.Version, StorageType = "minifigure+set"
        }, Guid.NewGuid(), ct);
        var excluded = await fixture.Check(destination, part, 1);
        Assert.False(excluded.Allowed);
        Assert.Contains("The storage type excludes this item.", excluded.Reasons);

        var move = new TransferCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = stock.PurchaseRevision, PurchaseId = stock.PurchaseId,
            SourcePlacementId = stock.PlacementId, SourceLocationId = source.Id, ConfirmedSourceLocationCode = source.Code,
            DestinationLocationId = destination.Id, ConfirmedDestinationLocationCode = destination.Code,
            Quantity = 1, Reason = "Fictional transfer after a type restriction changed", Backing = []
        };
        var transfers = new Transfers(fixture.Db);
        await RejectSql("storage_fit_conflict", () => transfers.Save(move, Guid.NewGuid(), ct));
        Assert.Equal((2L, 0L), (await fixture.PhysicalQuantity(source), await fixture.PhysicalQuantity(destination)));
        Assert.Equal(stock.PurchaseRevision, (await fixture.Purchase(stock.PurchaseId)).Revision);

        await fixture.Rules.Save(rule with
        {
            CommandId = Guid.NewGuid(), ExpectedVersion = changed.Result.Version, StorageType = "part+minifigure+set"
        }, Guid.NewGuid(), ct);
        var accepted = await transfers.Save(move, Guid.NewGuid(), ct);
        Assert.Equal(accepted, await transfers.Save(move, Guid.NewGuid(), ct));
        Assert.Equal((1L, 1L), (await fixture.PhysicalQuantity(source), await fixture.PhysicalQuantity(destination)));
    }

    private static StorageBinCommand BinRule(LocationRow bin, decimal? length = null, decimal? width = null, decimal? height = null) => new()
    {
        CommandId = Guid.NewGuid(), ExpectedVersion = 0, LocationId = bin.Id, LocationRevision = bin.Revision,
        Cabinet = null, Drawer = null, Slot = null, SortOrder = 0, StorageType = "any", Condition = "any",
        MixParts = null, MixColors = null, MixConditions = null, SeparateSpace = false, SkuLimit = null,
        LengthMm = length, WidthMm = width, HeightMm = height
    };

    private static StorageItemCommand ItemRule(Receipt item, decimal length, decimal width, decimal height) => new()
    {
        CommandId = Guid.NewGuid(), ExpectedVersion = 0, CatalogId = item.EntityId, CatalogRevision = item.Revision,
        LengthMm = length, WidthMm = width, HeightMm = height, LoosePercent = 65, StackedPercent = 100, KeepUpright = true
    };

    private static async Task RejectSql(string code, Func<Task> save)
    {
        var error = await Record.ExceptionAsync(save);
        switch (error)
        {
            case PostgresException databaseError:
                Assert.Equal(code, databaseError.ConstraintName);
                break;
            case Fault fault:
                Assert.Equal(409, fault.Status);
                Assert.Equal(code, fault.Code);
                break;
            default:
                Assert.Fail($"Expected a storage conflict ({code}). Received {error?.GetType().Name ?? "no rejection"}.");
                break;
        }
    }

    private sealed class Fixture(NpgsqlDataSource db, CancellationToken token) : IAsyncDisposable
    {
        private readonly References references = new(db);
        private readonly GatewaySettings gateway = new("https://storage-fixture.invalid", "fictional-storage-fixture-token",
            new byte[32], new IPEndPoint(IPAddress.Loopback, 1), Guid.NewGuid(), Guid.NewGuid());

        public NpgsqlDataSource Db => db;
        public CancellationToken Token => token;
        public StorageRules Rules { get; } = new(db);
        public Receiving Receiving { get; } = new(db);

        public static Fixture Create(bool partOut = false)
        {
            var main = Environment.GetEnvironmentVariable("BV_TEST_DB");
            Assert.SkipWhen(string.IsNullOrEmpty(main), "BV_TEST_DB with a dedicated bv_m2_test_ database is required.");
            var variable = partOut ? "BV_TEST_PART_OUT_DB" : "BV_TEST_STORAGE_DB";
            var selected = Environment.GetEnvironmentVariable(variable);
            Assert.False(string.IsNullOrEmpty(selected), $"Initialize {variable} using foundation verification.");
            var settings = new NpgsqlConnectionStringBuilder(selected);
            Assert.True(settings.Host is "127.0.0.1" or "::1" && settings.Username == "bv_api" &&
                settings.Database?.StartsWith("bv_m2_test_", StringComparison.Ordinal) == true);
            Assert.NotEqual(new NpgsqlConnectionStringBuilder(main).Database, settings.Database);
            if (!partOut) Assert.Equal("bv_m2_test_storage", settings.Database);
            return new Fixture(NpgsqlDataSource.Create(settings.ConnectionString), TestContext.Current.CancellationToken);
        }

        public Task<Receipt> Catalog(string name, string? itemNumber = null, int? color = 0, Receipt? previous = null,
            string condition = "new", string? variant = null, string source = "Fictional fixture catalog", string itemType = "part") => references.Save(new CatalogCommand
        {
            CommandId = Guid.NewGuid(), Id = previous?.EntityId, ExpectedRevision = previous?.Revision ?? 0,
            ItemType = itemType, ItemNumber = itemNumber ?? Guid.NewGuid().ToString("N"),
            Variant = variant, Name = name, ColorId = color, ColorState = color is null ? "not-applicable" : "known",
            Condition = condition, Completeness = "complete",
            Source = source, License = "operator-owned", Mapping = "confirmed"
        }, Guid.NewGuid(), token);

        public async Task<LocationRow> Bin(string name)
        {
            var code = $"FIT-{Guid.NewGuid():N}";
            var receipt = await references.Save(new LocationCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = name
            }, Guid.NewGuid(), token);
            return new LocationRow(receipt.EntityId, receipt.Revision, code.ToUpperInvariant(), name);
        }

        public async Task<AddPartCommand> Draft(Receipt item, LocationRow bin, int quantity)
        {
            var purchase = await Receiving.Save(new PurchaseCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = $"FIT-{Guid.NewGuid():N}",
                Source = "Fictional fixture purchase", Currency = "USD", OrderedQuantity = quantity, PendingChargeMinor = null
            }, Guid.NewGuid(), token);
            return new AddPartCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = purchase.Revision, PurchaseId = purchase.EntityId,
                CatalogId = item.EntityId, CatalogRevision = item.Revision, LocationId = bin.Id, ConfirmedLocationCode = bin.Code,
                Quantity = quantity, ItemCostMinor = 20 * quantity, AmountScaleVersion = 2
            };
        }

        public async Task<AddPartReceipt> Add(AddPartCommand command)
        {
            using var stations = new IntakeStations(db, gateway);
            return await Receiving.SaveAddPart(command, Guid.NewGuid(), true, stations, gateway.WorkspaceId, token);
        }

        public async Task<PurchaseRow> Purchase(Guid purchaseId) =>
            Assert.Single((await Receiving.CurrentSnapshot(true, token, priceScaleSupported: true)).Purchases, row => row.Id == purchaseId);

        public Task<StorageCheck> Check(LocationRow bin, Receipt item, int quantity) =>
            Rules.Check(bin.Id, item.EntityId, item.Revision, quantity, token);

        public async Task<long> PhysicalQuantity(LocationRow bin)
        {
            await using var connection = await db.OpenConnectionAsync(token);
            await using var count = Database.Query(connection, null, """
                SELECT coalesce(sum(quantity), 0)::bigint FROM brickvault.physical_stock_positions WHERE location_id=$1
                """, bin.Id);
            return Assert.IsType<long>(await count.ExecuteScalarAsync(token));
        }

        public async Task AssertNoIntake(AddPartCommand command)
        {
            var missing = await Assert.ThrowsAsync<Fault>(() => Receiving.AddPartReceiptFor(command.CommandId, token));
            Assert.Equal("add_part_receipt_missing", missing.Code);
            var purchase = await Purchase(command.PurchaseId);
            Assert.Equal(command.ExpectedRevision, purchase.Revision);
            Assert.Empty(purchase.Deliveries);
        }

        public ValueTask DisposeAsync() => db.DisposeAsync();
    }
}
