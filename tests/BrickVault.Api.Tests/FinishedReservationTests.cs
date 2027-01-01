using Xunit;

namespace BrickVault.Api.Tests;

public sealed class FinishedReservationTests
{
    private static readonly DateTime Start = new(2026, 3, 1, 10, 0, 0, DateTimeKind.Utc);
    private static readonly ObservedInventoryLot Lot = new("321", "Y", "TRAIN-1", "SET", "U", "C", 0, 1,
        "Box, no manual", false, null, "19.5000");
    private static readonly OrderRevisionLine Line = new("321", "TRAIN-1", "SET", 0, 1, "U", "C",
        "Box, no manual", "19.50", "USD", 1, 1);

    [Fact]
    public void AcquisitionMustBeInsideTheActiveLinkIncludingAmendmentEvidence()
    {
        string? Match(DateTime date, OrderLineAmendment? amendment = null) =>
            CustomerDemand.FinishedMismatch(Line, "USD", Lot, Start, date, amendment, true);
        var earlier = Start.AddTicks(-1);
        var later = Start.AddSeconds(1);
        Assert.Null(Match(Start));
        Assert.Equal("finished_acquisition_unverified", Match(earlier));
        Assert.Equal("finished_acquisition_unverified", Match(earlier, new(Start, later, true)));
        Assert.Equal("finished_acquisition_unverified", Match(Start, new(earlier, later, false)));
        Assert.Equal("finished_acquisition_unverified", Match(Start, new(later, later, false)));
        Assert.Null(Match(earlier, new(Start, later, false)));
    }

    [Fact]
    public void BuyerEvidenceMustMatchTheLinkedUnitExactlyBeforeAssignment()
    {
        string? Match(OrderRevisionLine line, string? currency = "USD", bool usable = true) =>
            CustomerDemand.FinishedMismatch(line, currency, Lot, Start, Start, null, usable);
        Assert.Null(Match(Line with { Quantity = 2 })); // Eligibility and one-unit capacity are separate.
        foreach (var different in new[] { Line with { Description = "No manual" }, Line with { Condition = "N" },
            Line with { InventoryId = "123" }, Line with { Completeness = "B" }, Line with { ColorId = 4 } })
            Assert.Equal("finished_terms_changed", Match(different));
        foreach (var different in new[] { Line with { UnitPrice = "19.5001" }, Line with { UnitPrice = null },
            Line with { CurrencyCode = null }, Line with { CurrencyCode = "EUR" } })
            Assert.Equal("finished_price_unverified", Match(different));
        Assert.Equal("finished_price_unverified", Match(Line, "EUR"));
        Assert.Equal("finished_inspection_required", Match(Line, usable: false));
    }
}
