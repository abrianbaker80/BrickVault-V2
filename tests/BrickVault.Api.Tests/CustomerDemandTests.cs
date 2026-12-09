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
}
