using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task FinishedReviewSearchFiltersBeforePagingAndDropsExplicitlyClosedReviews()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var receipt = await fixture.Receive(await fixture.Catalog("Fictional inventory marker"), 2);
        var bin = (Id: receipt.LocationId, receipt.Code);
        var outputs = new List<MovableBuild>();
        for (var i = 0; i < 3; i++)
        {
            var build = await AssembleForTransfer(fixture, db, token);
            await new FinishedTransfers(db).Save(FinishedMove(build.Posting.CommandId, 1, build.Bin, bin), Guid.NewGuid(), token);
            outputs.Add(build);
        }
        var ordered = outputs.OrderBy(b => b.Posting.CommandId).ToArray();
        var uninspected = ordered[0].Posting.CommandId;
        var found = ordered[1].Posting.CommandId;
        var missing = ordered[2].Posting.CommandId;
        var inspections = new FinishedInspections(db);
        await inspections.Save(ObserveFinished(found, 2, 0, bin, 2, "extra"), Guid.NewGuid(), token);
        await inspections.Save(ObserveFinished(missing, 2, 0, bin, 0, "missing"), Guid.NewGuid(), token);

        var stock = new StockRegister(db);
        Task<StockRegisterPage> Reviews(string? q = null, string? type = null, Guid? location = null,
            Guid? position = null, Guid? after = null, int limit = 1) =>
            stock.Search(q, type, location, position, after, limit, token, opening: true, finishedReview: true);

        var normal = await stock.Search(null, null, bin.Id, null, null, 1, token, opening: true);
        Assert.Equal((4L, 5L), (normal.MatchingPositions, normal.MatchingUnits));
        Assert.False(normal.FinishedReview);
        Assert.False(JsonSerializer.SerializeToElement(normal, Wire.Json).TryGetProperty("finishedReview", out _));
        Assert.DoesNotContain(normal.Finished?.Rows ?? [], p => p.Inspection?.ReviewRequired == true);

        var first = await Reviews(location: bin.Id);
        Assert.True(JsonSerializer.SerializeToElement(first, Wire.Json).GetProperty("finishedReview").GetBoolean());
        Assert.Equal((2L, 2L), (first.MatchingPositions, first.MatchingUnits));
        Assert.Equal(found, first.NextAfter);
        Assert.Empty(first.Rows);
        Assert.Null(first.Opening);
        Assert.Equal(found, Assert.Single(first.Finished!.Rows).PositionId);
        var second = await Reviews(location: bin.Id, after: first.NextAfter);
        Assert.Null(second.NextAfter);
        Assert.Equal((2L, 2L), (second.MatchingPositions, second.MatchingUnits));
        Assert.Equal(missing, Assert.Single(second.Finished!.Rows).PositionId);

        var alias = "Review-" + Guid.NewGuid().ToString("N")[..10];
        await new LocationRegistry(db).Save(new LocationLabelCommand
        {
            CommandId = Guid.NewGuid(), LocationId = bin.Id, ExpectedRevision = 1, Label = alias
        }, Guid.NewGuid(), token);
        var exact = await Reviews(alias.ToLowerInvariant(), "set", bin.Id, missing);
        Assert.Equal((1L, 1L), (exact.MatchingPositions, exact.MatchingUnits));
        Assert.Equal(missing, Assert.Single(exact.Finished!.Rows).PositionId);
        foreach (var empty in new[] {
            await Reviews(q: "unrelated-search-term", location: bin.Id),
            await Reviews(type: "part", location: bin.Id),
            await Reviews(location: ordered[2].Bin.Id, position: missing),
            await Reviews(position: uninspected),
            await Reviews(position: receipt.Placement.EntityId)
        })
        {
            Assert.True(empty.FinishedReview);
            Assert.Equal((0L, 0L), (empty.MatchingPositions, empty.MatchingUnits));
            Assert.Empty(empty.Rows);
            Assert.Null(empty.Opening);
            Assert.Null(empty.NextAfter);
        }

        var clean = ObserveFinished(found, 2, 1, bin, 1, "match", ordered[1].Posting.Output!.SetContents);
        await inspections.Save(clean, Guid.NewGuid(), token);
        Assert.Equal(2L, (await Reviews(location: bin.Id)).MatchingUnits);
        await inspections.Save(clean with { CommandId = Guid.NewGuid(), ExpectedInspectionVersion = 2, CloseReview = true },
            Guid.NewGuid(), token);
        var remaining = await Reviews(location: bin.Id);
        Assert.Equal((1L, 1L), (remaining.MatchingPositions, remaining.MatchingUnits));
        Assert.Equal(missing, Assert.Single(remaining.Finished!.Rows).PositionId);
        Assert.Null(remaining.NextAfter);
        Assert.Equal(found, Assert.Single((await stock.Search(null, null, bin.Id, found, null, 1, token,
            opening: true)).Finished!.Rows).PositionId);
    }
}
