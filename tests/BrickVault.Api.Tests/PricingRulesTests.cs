using System.Text;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class PricingRulesTests
{
    [Theory]
    [InlineData("1.0050", 10000, "USD", 101)]
    [InlineData("2.0050", 12500, "USD", 251)]
    [InlineData("124.5000", 10000, "JPY", 125)]
    [InlineData("1.0025", 10000, "KWD", 1003)]
    [InlineData("0.00005", 10000, "CLF", 1)]
    [InlineData("0.0049", 10000, "USD", null)]
    [InlineData("21474836.475", 10000, "USD", null)]
    [InlineData("-9.25", 10000, "USD", null)]
    [InlineData("1e2", 10000, "USD", null)]
    public void RestrictedRuleUsesRecordedCurrencyAndDecimalRounding(string input, int multiplier, string currency, int? expected) =>
        Assert.Equal(expected, Pricing.Calculate(input, multiplier, OfferPriceScale.Digits(currency)));

    [Theory]
    [InlineData("1.0000", "2.0000", "1.1000", "1.5000", "USD", 1, 2, "observed")]
    [InlineData("1.0000", "2.0000", "1.1000", "1.5000", "JPY", 1, 2, "failed")]
    [InlineData("1.0000", "2.0000", "2.1000", "1.5000", "USD", 1, 2, "failed")]
    [InlineData("1.0000", "2.0000", "1.1000", "1.5000", "USD", 3, 2, "failed")]
    [InlineData("0.0000", "0.0000", "0.0000", "0.0000", "USD", 0, 0, "unavailable")]
    public void GuideOnlyUsesScopeAndConsistentSampleStatistics(string minimum, string maximum, string average, string weighted,
        string currency, int count, int quantity, string expected)
    {
        var body = Encoding.UTF8.GetBytes($$"""
            {"data":{"item":{"no":"LAB-P","type":"PART"},"new_or_used":"U","currency_code":"{{currency}}",
              "min_price":"{{minimum}}","max_price":"{{maximum}}","avg_price":"{{average}}","qty_avg_price":"{{weighted}}",
              "unit_quantity":{{count}},"total_quantity":{{quantity}}
            } }
            """);
        var scope = new PricingGuideScope("bricklink-simulator", "PART", "LAB-P", "U", 5, "sold", "USD", "item-condition-color");
        var result = Pricing.ParseGuide(body, scope);
        Assert.Equal(expected, result.Status);
        if (expected == "observed") Assert.Equal(weighted, result.Evidence?.QuantityWeighted);
        else Assert.Null(result.Evidence);
    }
}
