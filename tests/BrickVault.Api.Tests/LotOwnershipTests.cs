using Xunit;

namespace BrickVault.Api.Tests;

public sealed class LotOwnershipTests
{
    private static readonly ObservedInventoryLot Observed = new("41001", "Y", "LAB-TRAIN", "SET", "U", "C", 0, 3,
        "Box and printed instructions included", false, null);
    private static readonly LotOwnershipOffer Boxed = new(Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), 1,
        "LAB-TRAIN", "set", "used", "not-applicable", null, "complete", null, "USD", 1950, new(true, true), 3, []);

    [Fact]
    public void SameCatalogVariantsRequireExplicitStructuredSetTerms()
    {
        var loose = Boxed with { SetContents = new(false, false) };
        Assert.True(LotOwnershipRules.SameVariant(Observed, Boxed));
        Assert.True(LotOwnershipRules.SameVariant(Observed, loose));
        Assert.True(LotOwnershipRules.ConfirmsSetContents(Boxed, new(true, true)));
        Assert.True(LotOwnershipRules.ConfirmsSetContents(loose, new(false, false)));
        Assert.False(LotOwnershipRules.ConfirmsSetContents(loose, new(true, true)));
        Assert.False(LotOwnershipRules.ConfirmsSetContents(Boxed, null));
        Assert.False(LotOwnershipRules.ConfirmsSetContents(Boxed with { SetContents = null }, null));
    }

    [Fact]
    public void RejectsUnknownColorSealedSetAndUnrepresentedAlternateVariant()
    {
        Assert.False(LotOwnershipRules.SameVariant(Observed, Boxed with { ColorState = "unknown" }));
        Assert.False(LotOwnershipRules.SameVariant(Observed, Boxed with { Variant = "alternate run" }));
        Assert.False(LotOwnershipRules.SameVariant(Observed with { ColorId = 1 }, Boxed));
        Assert.False(LotOwnershipRules.SameVariant(Observed with { Completeness = "S" }, Boxed));
        Assert.True(LotOwnershipRules.SameVariant(Observed with { Completeness = "B" }, Boxed with { Completeness = "incomplete" }));
        Assert.False(LotOwnershipRules.SameVariant(Observed with { Condition = "N" }, Boxed));
    }

    [Fact]
    public void OrderLineRequiresExactBuyerVisibleEvidenceForEveryItemType()
    {
        var line = new OrderRevisionLine("41001", "LAB-TRAIN", "SET", 0, 4, "U", "C", Observed.Description, null, null, 1, 1);
        Assert.True(LotOwnershipRules.SameOrderTerms(line, Observed));
        Assert.False(LotOwnershipRules.SameOrderTerms(line with { Completeness = null }, Observed));
        Assert.False(LotOwnershipRules.SameOrderTerms(line with { ItemNumber = "LAB- TRAIN" }, Observed));
        Assert.False(LotOwnershipRules.SameOrderTerms(line with { InventoryId = "41002" }, Observed));
        Assert.False(LotOwnershipRules.SameOrderTerms(line with { ItemType = "PART", Description = "Different grading" }, Observed with { ItemType = "PART" }));
        Assert.False(LotOwnershipRules.SameOrderTerms(line with { Description = null }, Observed with { Description = "" }));
    }

    [Fact]
    public void DatesMustBeWitnessedAndInsideHalfOpenBindingInterval()
    {
        var binding = new DateTime(2026, 1, 2, 0, 0, 0, DateTimeKind.Utc);
        var retirement = binding.AddDays(1);
        Assert.False(LotOwnershipRules.Contains(binding, retirement, binding.AddTicks(-1)));
        Assert.True(LotOwnershipRules.Contains(binding, retirement, binding));
        Assert.True(LotOwnershipRules.Contains(binding, retirement, retirement.AddTicks(-1)));
        Assert.False(LotOwnershipRules.Contains(binding, retirement, retirement));
        Assert.Equal((null, "order_time_unknown"), LotOwnershipRules.OrderTime(null, binding));
        Assert.Equal((null, "order_time_unverified"), LotOwnershipRules.OrderTime("2026-01-03T00:00:00Z", binding));
        Assert.Equal((binding, null), LotOwnershipRules.OrderTime("2026-01-01T18:00:00-06:00", binding));
    }

    [Fact]
    public void CommandDigestIsScopedAndPreservesTheOperatorsConfirmation()
    {
        var command = new BindSimLotCommand
        {
            CommandId = Guid.NewGuid(), SweepId = Guid.NewGuid(), InventoryId = "41001", OfferId = Boxed.Id,
            SelectionToken = new string('A', 64), SetContents = new(true, true), Reason = "Compared original box and instructions"
        };
        var digest = LotOwnershipRules.Digest("sim-lot-bind", command);
        Assert.Equal(digest, LotOwnershipRules.Digest("sim-lot-bind", command with { }));
        Assert.NotEqual(digest, LotOwnershipRules.Digest("sim-lot-bind", command with { SetContents = new(false, false) }));
        Assert.NotEqual(digest, LotOwnershipRules.Digest("sim-lot-retire", command));
    }
}
