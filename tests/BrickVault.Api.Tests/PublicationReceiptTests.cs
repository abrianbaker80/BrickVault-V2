using Xunit;

namespace BrickVault.Api.Tests;

public sealed class PublicationReceiptTests
{
    [Theory]
    [InlineData("create", 201, 201, "2014", "acknowledged")]
    [InlineData("create", 200, 200, "2014", "uncertain-response")]
    [InlineData("quantity", 200, 200, "2014", "acknowledged")]
    [InlineData("quantity", 201, 201, "2014", "uncertain-response")]
    [InlineData("terms", 200, 200, "2015", "uncertain-response")]
    [InlineData("delete", 204, null, null, "acknowledged")]
    [InlineData("delete", 200, 200, "2015", "uncertain-response")]
    [InlineData("delete", 204, 204, "2014", "uncertain-response")]
    public void AcknowledgementRequiresTheOperationSpecificStatusAndIdentity(string operation, int status, int? meta,
        string? returned, string expected)
    {
        var reply = new MarketplaceHttpResult(true, status, meta.HasValue ? [1] : null, null);
        Assert.Equal(expected, PublicationWire.ClassifyReceipt(operation, "2014", reply, meta, returned));
    }
}
