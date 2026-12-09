using Xunit;

namespace BrickVault.Api.Tests;

public sealed class LotReadbackTests
{
    private static readonly SetContents Boxed = new(true, true);
    private static readonly DateTime ObservedAt = new(2026, 1, 1, 0, 0, 0, DateTimeKind.Utc);
    private static readonly LotOwnershipOffer Offer = new(Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), 1,
        "LAB-TRAIN", "set", "used", "not-applicable", null, "complete", null, "USD", 1950, true, Boxed, 3, []);
    private static readonly ObservedInventoryLot Lot = new("41001", "Y", "LAB-TRAIN", "SET", "U", "C", 0, 3,
        "Original box and printed instructions included", false, null, "19.5000");
    private static readonly LotOwnership.ReadbackEvidence Binding = new(Lot.InventoryId, Offer.Id, Guid.NewGuid(),
        Guid.NewGuid(), ObservedAt, 3, "Y", null, Lot.Description, Boxed, 3, false, ObservedAt, Lot);

    [Theory]
    [InlineData(2)]
    [InlineData(0)]
    public void ComparesTheCurrentBackingIncludingWhenABuyerReservedTheLastUnit(int remaining)
    {
        var result = LotOwnership.CompareReadback(Binding with { Lot = Lot with { Quantity = remaining } },
            Offer with { BackedQuantity = remaining }, true, true, "complete");
        Assert.Equal("matched", result.State);
        Assert.Empty(result.Issues);
        Assert.Equal(Binding.BindingId, result.BindingId);
        Assert.Equal((3, remaining, (int?)remaining), (result.Expected.InitialQuantity, result.Expected.BackedQuantity, result.Expected.Quantity));
        Assert.Equal("19.50", result.Expected.UnitPrice);
        Assert.Equal("19.5000", result.Lot?.UnitPrice);
    }

    [Fact]
    public void ComparesEveryObservedFieldAndDoesNotRoundAwayAPriceChange()
    {
        var conflicted = Lot with { Quantity = 5, Description = Lot.Description + " ", Condition = "N", UnitPrice = "19.500000000000000000000000000000001",
            Scope = "S", IsStockRoom = true, StockRoomId = "A" };
        var result = Compare(Binding with { Lot = conflicted });
        Assert.Equal("mismatch", result.State);
        Assert.Equal(new[] { "catalog_identity_mismatch", "scope_mismatch", "description_mismatch", "quantity_mismatch", "unit_price_mismatch" }, result.Issues);
        Assert.Equal(conflicted, result.Lot);
        Assert.Equal(Binding.Description, result.Expected.Description);
        Assert.Equal(Boxed, result.Expected.SetContents);
    }

    [Theory]
    [InlineData("complete", "missing")]
    [InlineData("incomplete", "unverified")]
    [InlineData("unfinished", "unverified")]
    public void OmittedLotsRemainAttachedToTheirBindingsAndDoNotBecomeZero(string attempt, string state)
    {
        var result = Compare(Binding with { Lot = null, ObservedAt = null }, sweepStatus: attempt);
        Assert.Equal(state, result.State);
        Assert.Null(result.Lot);
        Assert.Null(result.ObservedAt);
        Assert.Equal(Binding.BindingId, result.BindingId);
        Assert.Contains("lot_not_observed", result.Issues);
        Assert.Equal(attempt != "complete", result.Issues.Contains("incomplete_sweep"));
    }

    [Fact]
    public void PartialSweepRetainsPresentEvidenceAndNeverMatches()
    {
        var result = Compare(Binding with { Lot = Lot with { Quantity = 4 } }, sweepStatus: "incomplete");
        Assert.Equal("unverified", result.State);
        Assert.Equal(new[] { "incomplete_sweep", "quantity_mismatch" }, result.Issues);
        Assert.Equal(4, result.Lot?.Quantity);
        Assert.Equal(ObservedAt, result.ObservedAt);
    }

    [Fact]
    public void PriceUnknownOrCurrencyIncompatibleCannotMatch()
    {
        var legacy = Compare(Binding with { Lot = Lot with { UnitPrice = null } });
        Assert.Equal("unverified", legacy.State);
        Assert.Equal("observed_price_unknown", Assert.Single(legacy.Issues));
        var foreign = Compare(Binding, Offer with { Currency = "JPY", UnitPriceMinor = 1500 });
        Assert.Equal("unverified", foreign.State);
        Assert.Null(foreign.Expected.UnitPrice);
        Assert.Equal(("JPY", 1500, true), (foreign.Expected.Currency, foreign.Expected.UnitPriceMinor, foreign.Expected.PriceScaleVerified));
        Assert.Equal("price_currency_unverified", Assert.Single(foreign.Issues));
    }

    [Fact]
    public void HistoricalEvidencePredatingBindingAndPartialQuantityBaselinesCannotMatch()
    {
        var earlier = Compare(Binding with { PredatesEvidence = true, Lot = Lot with { Quantity = 9 } });
        Assert.Equal("unverified", earlier.State);
        Assert.Equal("sweep_predates_binding_evidence", Assert.Single(earlier.Issues));
        Assert.Equal(9, earlier.Lot?.Quantity);
        var partial = Compare(Binding with { InitialBackedQuantity = 5 });
        Assert.Equal("unverified", partial.State);
        Assert.Equal("local_quantity_baseline_unverified", Assert.Single(partial.Issues));
        Assert.Null(partial.Expected.Quantity);
    }

    private static LotReadbackRow Compare(LotOwnership.ReadbackEvidence binding, LotOwnershipOffer? offer = null,
        string sweepStatus = "complete") => LotOwnership.CompareReadback(binding, offer ?? Offer, true, true, sweepStatus);
}
