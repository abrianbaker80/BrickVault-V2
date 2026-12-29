using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class ItemCostTests
{
    [Theory]
    [InlineData("USD", 1, 0.1, 1)]
    [InlineData("USD", 3, 0.3, 1)]
    [InlineData("USD", 10, 1, 1)]
    [InlineData("JPY", 3, 0.003, 3)]
    [InlineData("KWD", 3, 3, 0)]
    [InlineData("CLF", 3, 30, 0)]
    public void ExactUnitCostExtendsWithoutCentRounding(string currency, int quantity, decimal minor, int extra)
    {
        Assert.Equal(extra, ReceiptPrecision.ItemCostDigits(currency, quantity, minor));
        Assert.Equal(quantity * 0.001m, FinancialMoney.Receipt(minor, currency));
    }

    [Fact]
    public void OlderReceiptAndReplayedAmountsKeepTheirScale()
    {
        Assert.True(ReceiptPrecision.ValidCost(null, null));
        Assert.True(ReceiptPrecision.ValidCost(2, 0m));
        Assert.True(ReceiptPrecision.ValidCost(1, 1m));
        Assert.False(ReceiptPrecision.ValidCost(1, 0.1m));
        Assert.False(ReceiptPrecision.ValidCost(null, 0.1m, legacy: true));
        Assert.False(ReceiptPrecision.ValidCost(2, null));
        Assert.False(ReceiptPrecision.ValidCost(2, 0.0001m));
        Assert.Equal(1, ReceiptPrecision.DeliveryCostDigits("USD", 0.5m));
        Assert.Equal(0, ReceiptPrecision.DeliveryCostDigits("CLF", 1m));
        Assert.Throws<Fault>(() => ReceiptPrecision.DeliveryCostDigits("USD", 0.05m));
        Assert.Throws<Fault>(() => ReceiptPrecision.ItemCostDigits("USD", 3, 1m));
        Assert.Throws<Fault>(() => ReceiptPrecision.ItemCostDigits("CLF", 1, 1m));
    }

    [Fact]
    public void RejectAmountsThatWouldSilentlyUnderflowOrRound()
    {
        var options = new JsonSerializerOptions { Converters = { new ItemCostJson() } };
        Assert.Throws<JsonException>(() => JsonSerializer.Deserialize<decimal?>("1e-40", options));
        Assert.Throws<JsonException>(() => JsonSerializer.Deserialize<decimal?>("0.0010000000000000000000000000001", options));
        Assert.Equal(0.001m, JsonSerializer.Deserialize<decimal?>("0.001", options));
        Assert.Equal("123", JsonSerializer.Serialize<decimal?>(123, options));
        Assert.Equal("0.3", JsonSerializer.Serialize(JsonSerializer.Deserialize<decimal?>("0.30", options), options));
        Assert.Equal("123", JsonSerializer.Serialize(JsonSerializer.Deserialize<decimal?>("123.00", options), options));
    }

    [Fact]
    public void LargeFractionalSubtotalsTravelAsExactText()
    {
        var balances = new StockBalances(1,0,0,1,0,1,0,1,0,0.3m,99999999999999.999m);
        var wire = JsonSerializer.SerializeToElement(balances, Wire.Json);
        Assert.Equal(0.3m, wire.GetProperty("knownItemCostMinor").GetDecimal());
        Assert.Equal("99999999999999.999", wire.GetProperty("knownPurchaseComponentsMinor").GetString());
        Assert.Equal(balances, wire.Deserialize<StockBalances>(Wire.Json));
    }
}
