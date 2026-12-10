using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class FinancialReportPrecisionTests
{
    [Fact]
    public void AmountsKeepExactDecimalTextAndCountsRemainNumeric()
    {
        var estimate = new FinancialEstimate("USD", 9007199254740993.12345678m, 8, 0);
        var json = JsonSerializer.SerializeToElement(estimate, FinancialRoutes.ReportJson);
        Assert.Equal("9007199254740993.12345678", json.GetProperty("askingValue").GetString());
        Assert.Equal(8, json.GetProperty("quantity").GetInt32());
        var unknown = JsonSerializer.SerializeToElement(estimate with { AskingValue = null }, FinancialRoutes.ReportJson);
        Assert.Equal(JsonValueKind.Null, unknown.GetProperty("askingValue").ValueKind);
    }
}
