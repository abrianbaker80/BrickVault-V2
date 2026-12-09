using System.Text;
using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class SimulatedInventoryTests
{
    private const string Example = """
        {"meta":{"code":200},"data":[{"inventory_id":41001,"item":{"no":"00001","type":"SET"},"color_id":0,
        "quantity":0,"unit_price":"19.5000","description":"Original box and manual","remarks":"Fictional private bin note",
        "is_stock_room":false,"new_or_used":"U","completeness":"C"}]}
        """;

    [Fact]
    public void PreservesOriginalLotIdentityAndObservedZeroWithoutPrivateRemarks()
    {
        var reading = SimulatedInventoryClient.Decode(Encoding.UTF8.GetBytes(Example), "Y", []);
        Assert.Null(reading.Failure);
        var lot = Assert.Single(reading.Lots);
        Assert.Equal(("41001", "00001", "SET", "U", "C", 0, 0), (lot.InventoryId, lot.ItemNumber, lot.ItemType,
            lot.Condition, lot.Completeness, lot.ColorId, lot.Quantity));
        Assert.Equal("Original box and manual", lot.Description);
        Assert.Equal("19.5000", lot.UnitPrice);
        Assert.DoesNotContain("Fictional private", JsonSerializer.Serialize(lot, Wire.Json));

        var largeId = Example.Replace("41001", "9007199254740993");
        Assert.Equal("9007199254740993", Assert.Single(SimulatedInventoryClient.Decode(
            Encoding.UTF8.GetBytes(largeId), "Y", []).Lots).InventoryId);
    }

    [Theory]
    [InlineData("\"code\":200", "\"code\":403")]
    [InlineData("\"quantity\":0", "\"quantity\":null")]
    [InlineData("\"quantity\":0", "\"quantity\":-1")]
    [InlineData("\"quantity\":0", "\"quantity\":\"0\"")]
    [InlineData("\"quantity\":0", "\"quantity\":1,\"quantity\":0")]
    [InlineData("\"inventory_id\":41001", "\"inventory_id\":1.23")]
    [InlineData("\"unit_price\":\"19.5000\"", "\"unit_price\":19.5")]
    [InlineData("\"unit_price\":\"19.5000\"", "\"unit_price\":\"-19.5000\"")]
    [InlineData("\"unit_price\":\"19.5000\"", "\"unit_price\":\"1.95E1\"")]
    [InlineData("\"unit_price\":\"19.5000\"", "\"unit_price\":\"19.5000 \\n\"")]
    [InlineData("\"is_stock_room\":false", "\"is_stock_room\":true")]
    [InlineData("\"is_stock_room\":false", "\"is_stock_room\":false,\"stock_room_id\":\"B\"")]
    [InlineData("\"no\":\"00001\"", "\"no\":null")]
    public void InconsistentOrMalformedScopeIsNeverAnObservedZero(string old, string changed)
    {
        var result = SimulatedInventoryClient.Decode(Encoding.UTF8.GetBytes(Example.Replace(old, changed)), "Y", []);
        Assert.Equal("invalid-response", result.Failure);
        Assert.Empty(result.Lots);
    }

    [Fact]
    public void DuplicatedLotOnEitherScopeLeavesTheWholeScopeUnobserved()
    {
        using var doc = JsonDocument.Parse(Example);
        var row = doc.RootElement.GetProperty("data")[0].GetRawText();
        var data = Encoding.UTF8.GetBytes(Example.Replace(row, row + "," + row));
        Assert.Equal("invalid-response", SimulatedInventoryClient.Decode(data, "Y", []).Failure);
        var second = Encoding.UTF8.GetBytes(Example.Replace("\"is_stock_room\":false", "\"is_stock_room\":true,\"stock_room_id\":\"A\""));
        Assert.Equal("invalid-response", SimulatedInventoryClient.Decode(second, "S", ["41001"]).Failure);
        Assert.Equal("A", Assert.Single(SimulatedInventoryClient.Decode(second, "S", []).Lots).StockRoomId);
    }

    [Fact]
    public void ACompleteEmptyScopeHasNoFailure()
    {
        var result = SimulatedInventoryClient.Decode("""{"meta":{"code":200},"data":[]}"""u8.ToArray(), "Y", []);
        Assert.Null(result.Failure);
        Assert.Empty(result.Lots);
    }

    [Theory]
    [InlineData("")]
    [InlineData("\"unit_price\":null,")]
    public void UnknownPriceRetainsTheUnpricedObservationShape(string price)
    {
        var result = SimulatedInventoryClient.Decode(Encoding.UTF8.GetBytes(Example.Replace("\"unit_price\":\"19.5000\",", price)), "Y", []);
        Assert.Null(result.Failure);
        var lot = Assert.Single(result.Lots);
        Assert.Null(lot.UnitPrice);
        Assert.DoesNotContain("unitPrice", JsonSerializer.Serialize(lot, Wire.Json));
    }
}
