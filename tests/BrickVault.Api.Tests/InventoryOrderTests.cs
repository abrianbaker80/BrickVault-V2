using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task InventoryOrderHistoryRequiresExactDecimalIdsAndDoesNotInventAnOrder()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var lots = new LotOwnership(db);
        const string id = "9223372036854775807";
        foreach (var invalid in new[] { "", "0", "005", " 1", "+2", "12.5", "9223372036854775808" })
        {
            var badLot = await Assert.ThrowsAsync<Fault>(() => lots.InventoryOrders(invalid, null, token));
            Assert.Equal((400, "invalid_inventory_id"), (badLot.Status, badLot.Code));
            var badOrder = await Assert.ThrowsAsync<Fault>(() => lots.InventoryOrders(id, invalid, token));
            Assert.Equal((400, "invalid_order_id"), (badOrder.Status, badOrder.Code));
        }

        var page = await lots.InventoryOrders(id, id, token);
        Assert.Equal(id, page.InventoryId);
        Assert.Equal("bricklink-simulator", page.Source);
        Assert.Empty(page.Rows);
        Assert.Null(page.NextBefore);
    }
}
