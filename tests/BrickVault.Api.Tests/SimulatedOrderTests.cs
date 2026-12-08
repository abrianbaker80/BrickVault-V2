using System.Text;
using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class SimulatedOrderTests
{
    [Fact]
    public void DecodesOnlyCanonicalOrderIdsAtFullInt64Precision()
    {
        var result = Decode("""
            {"meta":{"code":200},"data":[{"order_id":1,"buyer_name":"Fictional Buyer","payment":{"amount":12}},
            {"order_id":9007199254740993,"status":"CANCELLED"},{"order_id":9223372036854775807}]}
            """);

        Assert.Null(result.Failure);
        Assert.Equal(["1", "9007199254740993", "9223372036854775807"], result.OrderIds);
        Assert.DoesNotContain("Fictional Buyer", JsonSerializer.Serialize(result, Wire.Json));
    }

    [Fact]
    public void EmptyScopeIsAnObservedZero()
    {
        var result = Decode("""{"meta":{"code":200},"data":[]}""");
        Assert.Null(result.Failure);
        Assert.Empty(Assert.IsType<List<string>>(result.OrderIds));
    }

    [Theory]
    [InlineData("{")]
    [InlineData("""{"data":[]}""")]
    [InlineData("""{"meta":{"code":403},"data":[]}""")]
    [InlineData("""{"meta":{"code":200,"code":200},"data":[]}""")]
    [InlineData("""{"meta":{"code":200},"data":null}""")]
    [InlineData("""{"meta":{"code":200},"data":[{"order_id":1},{"order_id":1}]}""")]
    [InlineData("""{"meta":{"code":200},"data":[{"order_id":1,"order_id":2}]}""")]
    public void UnusableResponseNeverBecomesAnEmptyOrPartialRead(string body)
    {
        var result = Decode(body);
        Assert.Equal("invalid-response", result.Failure);
        Assert.Null(result.OrderIds);
    }

    [Theory]
    [InlineData("0")]
    [InlineData("-1")]
    [InlineData("1.5")]
    [InlineData("1.0")]
    [InlineData("1e0")]
    [InlineData("\"1\"")]
    [InlineData("null")]
    [InlineData("9223372036854775808")]
    public void RejectsNonCanonicalOrOutOfRangeProviderIds(string id)
    {
        var result = Decode("{\"meta\":{\"code\":200},\"data\":[{\"order_id\":42},{\"order_id\":" + id + "}]}");
        Assert.Equal("invalid-response", result.Failure);
        Assert.Null(result.OrderIds);
    }

    private static OrderScopeObservation Decode(string body) => SimulatedOrderClient.Decode(Encoding.UTF8.GetBytes(body));
}
