using Xunit;

namespace BrickVault.Api.Tests;

public sealed class CustomerDemandTests
{
    [Fact]
    public void BuyerPriorityPreservesExistingHoldsAndUsesOnlyWitnessedCapacityAfterRelease()
    {
        var initial = CustomerDemand.AdditionalCapacity(6, null, buyer: 0, otherOffers: 0, quarantined: 0, held: 4);
        Assert.Equal(2, initial);
        Assert.Equal(0, CustomerDemand.AdditionalCapacity(6, 5, buyer: initial, otherOffers: 0, quarantined: 0, held: 4));
        var afterRelease = CustomerDemand.AdditionalCapacity(6, 5, buyer: initial, otherOffers: 0, quarantined: 0, held: 2);
        Assert.Equal(1, CustomerDemand.AllocateReleased(shortfall: 1, released: 2, capacity: afterRelease));
        Assert.Equal(0, CustomerDemand.AllocateReleased(shortfall: 1, released: 2, capacity: 0));
        Assert.Equal(2, CustomerDemand.MinimumRelease(room: -1, held: 3));
        Assert.Null(CustomerDemand.MinimumRelease(room: -1, held: 1));
    }

    [Fact]
    public void CapacityProtectsOtherCommitmentsAndWitnessedSurplusDoesNotCreateStock()
    {
        Assert.Equal(2, CustomerDemand.AdditionalCapacity(10, 20, buyer: 2, otherOffers: 3, quarantined: 1, held: 2));
        Assert.Equal(1, CustomerDemand.AllocateReleased(shortfall: 3, released: 1, capacity: 2));
    }

    [Theory]
    [InlineData("PAID", true)]
    [InlineData("PROCESSING", true)]
    [InlineData("PACKED", false)]
    [InlineData("CANCELLED", false)]
    [InlineData("COMPLETED", false)]
    [InlineData("UNKNOWN", false)]
    public void OnlySupportedOpenStatusesCanCreateBuyerReservations(string status, bool expected) =>
        Assert.Equal(expected, CustomerDemand.OpenStatus(status));

    [Theory]
    [InlineData("PAID", true)]
    [InlineData("PICKED", false)]
    [InlineData("SHIPPED", false)]
    [InlineData("PACKED", false)]
    [InlineData("UNRECOGNIZED", false)]
    public void OnlyProvenInBinHistoryAllowsCancellationOrRemoval(string prior, bool safe)
    {
        Assert.Equal(safe, CustomerDemand.SafeCustodyStatus(prior));
        Assert.Equal(safe, CustomerDemand.CanClear("CANCELLED", 0, trusted: true, custodyUncertain: !safe));
        Assert.Equal(safe, CustomerDemand.CanClear("PAID", 0, trusted: true, custodyUncertain: !safe));
        Assert.False(CustomerDemand.CanClear("CANCELLED", 0, trusted: false, custodyUncertain: false));
    }

    [Fact]
    public void DefiniteCapacityReleasesAreSortedBeforeNewReservations()
    {
        var change = new[] { (Id: "A", State: "active", Backed: 0, Quantity: 3), (Id: "B", State: "cancelled", Backed: 3, Quantity: 0),
            (Id: "C", State: "review", Backed: 4, Quantity: 0), (Id: "D", State: "active", Backed: 3, Quantity: 1) };
        Assert.Equal(["B", "D", "A", "C"], change.OrderByDescending(line =>
            CustomerDemand.ReleasesBeforeGrowth(line.State, line.Backed, line.Quantity)).ThenBy(line => line.Id).Select(line => line.Id));
    }

    [Fact]
    public void ConvertsSellerBackingAcrossThePoolBeforeConsideringUnlistedStock()
    {
        Assert.Equal([(1, 2, 2), (0, 1, 0)], CustomerDemand.AllocateAcrossSources(3, [(3, 0), (2, 2)]));
        Assert.Equal([(0, 1, 1), (1, 2, 2), (0, 1, 0)], CustomerDemand.AllocateAcrossSources(4, [(3, 1), (2, 2)]));
    }

    [Fact]
    public void ALineRemovedBeforeCustodyUncertaintyIsNotBroughtBackByAnotherLotsLaterReview()
    {
        // Revision 1 originally contained the lot. Revision 2 safely removed it, and revision 3 became uncertain.
        Assert.Equal(2, CustomerDemand.HistoryStart(revision: 4, firstUncertain: 3));
        Assert.False(CustomerDemand.CarryMissingLine(previousState: "cancelled", historicalQuantity: 0));
        Assert.True(CustomerDemand.CarryMissingLine(previousState: "active", historicalQuantity: 2));
        Assert.True(CustomerDemand.CarryMissingLine(previousState: null, historicalQuantity: 2));
    }
}
