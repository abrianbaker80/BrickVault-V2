using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class MarketplaceAdmissionTests
{
    [Fact]
    public void RetryAfterIsNeverShortenedWithinTheSupportedDayAndJitterIsBounded()
    {
        Assert.Equal(62, MarketplaceAdmission.BackoffSeconds(1, TimeSpan.FromSeconds(61.1)));
        Assert.Equal(86400, MarketplaceAdmission.BackoffSeconds(9, TimeSpan.FromDays(2)));
        Assert.InRange(MarketplaceAdmission.BackoffSeconds(2, null), 8, 11);
        Assert.InRange(MarketplaceAdmission.BackoffSeconds(10, null), 300, 303);
    }

    [Theory]
    [InlineData("admission-budget")]
    [InlineData("admission-cooldown")]
    [InlineData("admission-busy")]
    [InlineData("throttled")]
    [InlineData("maintenance")]
    public void DeferredItemsKeepTheTrustedHeaderMarkerWithoutOpeningARevisionReview(string reason)
    {
        var read = new OrderReadResult(null, "items", reason, 12);
        Assert.Equal(12, read.SimulatorRevision);
        Assert.Equal(("deferred", reason, "items"), OrderRevisions.Decide(read, null, null, null));
        Assert.DoesNotContain("deferred", OrderRevisions.ReviewDecisionStatuses);
    }

    [Theory]
    [InlineData("http://example.invalid/api/store/v1/orders")]
    [InlineData("//example.invalid/api/store/v1/orders")]
    [InlineData("../outside")]
    [InlineData("..\\outside")]
    public async Task EscapingTheFixedLoopbackStorePathFailsBeforeAdmission(string path)
    {
        await using var db = NpgsqlDataSource.Create("Host=127.0.0.1;Database=unused");
        using var client = new SimulatedStoreClient(45210, new MarketplaceAdmission(db));
        Assert.Throws<ArgumentException>(() => { _ = client.Send(HttpMethod.Get, path, null, MarketplaceCallKind.Order, CancellationToken.None); });
    }
}
