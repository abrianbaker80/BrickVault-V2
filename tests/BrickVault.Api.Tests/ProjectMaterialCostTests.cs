using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MaterialCostsSelectEachReceiptSlotOnceAcrossBinsAndReflectLaterInvoiceChanges()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional split receipt beam");
        var (delivery, bins) = await ReceiveCostLayer(db, item, "USD", 1.1m, 2, 1);
        var plan = Plan(Line(item, 3));
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(plan.Id, project.Revision);
        var first = await fixture.Save(Hold(bins[0], plan.Name, 2, bins[1].Placement.Revision, link));
        var second = await fixture.Save(Hold(bins[1], plan.Name, 1, first.Revision, link));
        var released = await fixture.Save(Release(bins[0], first, second.Revision, 1));
        var manual = await fixture.Save(Hold(bins[0], plan.Name, 1, released.Revision));

        var projects = new BuildProjects(db);
        Task<ProjectMaterialCosts> Preview() => projects.MaterialCosts(plan.Id, project.Revision, token);
        var preview = await Preview();
        Assert.Equal((plan.Id, project.Revision), (preview.ProjectId, preview.Revision));
        var row = Assert.Single(preview.Receipts);
        Assert.Equal((delivery.EntityId, "USD"), (row.DeliveryId, row.Currency));
        Assert.Equal(2, row.Quantity);
        Assert.Equal(0, row.ReviewQuantity);
        // The first two receipt slots are worth 0.3 and 0.4 minor units.
        Assert.Equal("0.7", row.ItemCostMinor);
        Assert.Equal("0", row.AdjustmentMinor);
        Assert.True(row.AdjustmentsComplete);
        var repeated = Assert.Single((await Preview()).Receipts);
        Assert.Equal((row.DeliveryId, row.Quantity, row.ItemCostMinor, row.AdjustmentMinor),
            (repeated.DeliveryId, repeated.Quantity, repeated.ItemCostMinor, repeated.AdjustmentMinor));
        var stock = await fixture.PositionHolds(bins[0]);
        Assert.Equal((manual.Revision, 2, 2), (stock.PurchaseRevision, stock.LedgerQuantity, stock.ReservedQuantity));

        Task<Receipt> AddCharge(string kind, int? amount, int revision) => new Receiving(db).Save(new InvoiceComponentCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = bins[0].PurchaseId, ExpectedRevision = revision,
            Currency = "USD", ComponentKind = kind, AmountMinor = amount, Source = "Fictional revised supplier invoice"
        }, Guid.NewGuid(), token);
        var freight = await AddCharge("freight", 5, manual.Revision);
        var discount = await AddCharge("discount", 3, freight.Revision);
        var adjusted = Assert.Single((await Preview()).Receipts);
        Assert.True(adjusted.AdjustmentsComplete);
        Assert.Equal(("0.7", "1"), (adjusted.ItemCostMinor, adjusted.AdjustmentMinor));
        var pending = await AddCharge("fee", null, discount.Revision);
        var incomplete = Assert.Single((await Preview()).Receipts);
        Assert.False(incomplete.AdjustmentsComplete);
        Assert.Equal(("0.7", "1"), (incomplete.ItemCostMinor, incomplete.AdjustmentMinor));

        await fixture.Count(bins[1], pending.Revision, 0);
        var disputed = Assert.Single((await Preview()).Receipts);
        Assert.Equal(1, disputed.Quantity);
        Assert.Equal(1, disputed.ReviewQuantity);
        Assert.Equal("0.3", disputed.ItemCostMinor);
        Assert.Equal(1, (await fixture.PositionHolds(bins[1])).ReservedQuantity);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task HeldEstimateFollowsOpenReceiptSlotsAfterLossAndRecoveryWithoutChangingTheHold()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Catalog("Fictional fractional receipt");
        var (_, bins) = await ReceiveCostLayer(db, item, "USD", 1.1m, 3);
        var bin = Assert.Single(bins);
        var projects = new BuildProjects(db);
        var plan = Plan(Line(item, 1));
        var project = await fixture.Save(plan);
        var held = await fixture.Save(Hold(bin, plan.Name, 1, bin.Placement.Revision, new(plan.Id, project.Revision)));
        async Task Check(string expected)
        {
            var row = Assert.Single((await projects.MaterialCosts(plan.Id, project.Revision, token)).Receipts);
            Assert.Equal(expected, row.ItemCostMinor);
            Assert.Equal(held.EntityId, Assert.Single(row.Holds).HoldId);
            Assert.Equal(1, row.Quantity);
        }

        await Check("0.3");
        var witness = await fixture.Count(bin, held.Revision, 2);
        var posted = await new StockLosses(db).Save(new StockLossCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = witness.Revision, PurchaseId = bin.PurchaseId,
            PositionId = bin.Placement.EntityId, LocationId = bin.LocationId, ConfirmedLocationCode = bin.Code,
            CaseId = witness.EntityId, ExpectedObservationId = witness.EntityId,
            Reason = "Fictional missing unit outside the hold", OfferReductions = []
        }, Guid.NewGuid(), token);
        await Check("0.4");
        await new StockLossRecoveries(db).Save(new StockLossRecoveryCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = posted.Revision, PurchaseId = bin.PurchaseId,
            PositionId = bin.Placement.EntityId, LocationId = bin.LocationId, ConfirmedLocationCode = bin.Code,
            PostingId = posted.EntityId, CatalogId = item.EntityId, CatalogRevision = item.Revision,
            ConfirmedIdentity = true, Reason = "Fictional unit recovered and inspected", Allocations = [new(null, 1, 0)]
        }, Guid.NewGuid(), token);
        await Check("0.3");
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task MaterialCostsPreserveZeroUnknownAndCurrencyAndRequireTheCurrentProjectRevision()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var identity = Fixture.NewCatalog("Fictional matching stock in two currencies");
        var item = await fixture.Save(identity);
        var (freeDelivery, freeBins) = await ReceiveCostLayer(db, item, "JPY", 0m, 1);
        var (unknownDelivery, unknownBins) = await ReceiveCostLayer(db, item, "USD", null, 1);
        var plan = Plan(Line(item, 2));
        var project = await fixture.Save(plan);
        var link = new BuildProjectLink(plan.Id, project.Revision);
        await fixture.Save(Hold(freeBins[0], plan.Name, 1, freeBins[0].Placement.Revision, link));
        await fixture.Save(Hold(unknownBins[0], plan.Name, 1, unknownBins[0].Placement.Revision, link));

        var projects = new BuildProjects(db);
        var changed = await fixture.Save(Edit(plan, project.Revision) with { Priority = 8 });
        await Conflict(() => projects.MaterialCosts(plan.Id, project.Revision, token));
        var preview = await projects.MaterialCosts(plan.Id, changed.Revision, token);
        Assert.Equal(changed.Revision, preview.Revision);
        var expectedReceipts = new[] { freeDelivery.EntityId, unknownDelivery.EntityId }.Order().ToArray();
        Assert.Equal(expectedReceipts, preview.Receipts.Select(row => row.DeliveryId).Order());
        var free = Assert.Single(preview.Receipts, row => row.DeliveryId == freeDelivery.EntityId);
        var unknown = Assert.Single(preview.Receipts, row => row.DeliveryId == unknownDelivery.EntityId);
        Assert.Equal(("JPY", "0"), (free.Currency, free.ItemCostMinor));
        Assert.Equal("USD", unknown.Currency);
        Assert.Null(unknown.ItemCostMinor);
        Assert.All(preview.Receipts, row =>
        {
            Assert.Equal(1, row.Quantity);
            Assert.Equal(0, row.ReviewQuantity);
            Assert.Equal("0", row.AdjustmentMinor);
            Assert.True(row.AdjustmentsComplete);
        });

        await fixture.Save(identity with
        {
            Id = item.EntityId, CommandId = Guid.NewGuid(), ExpectedRevision = item.Revision,
            Name = "Fictional revised catalog description"
        });
        var suspended = await projects.MaterialCosts(plan.Id, changed.Revision, token);
        Assert.Equal(expectedReceipts, suspended.Receipts.Select(row => row.DeliveryId).Order());
        Assert.All(suspended.Receipts, row =>
        {
            Assert.Equal(0, row.Quantity);
            Assert.Equal(1, row.ReviewQuantity);
            Assert.Null(row.ItemCostMinor);
        });
    }

    private static Fixture OpenMaterialCostFixture(out NpgsqlDataSource db)
    {
        var connection = Environment.GetEnvironmentVariable("BV_TEST_PROJECTS_DB");
        Assert.SkipWhen(string.IsNullOrEmpty(connection), "BV_TEST_PROJECTS_DB with the dedicated project test database is required.");
        var settings = new NpgsqlConnectionStringBuilder(connection);
        Assert.True(settings.Host is "127.0.0.1" or "::1" && settings.Username == "bv_api" &&
            settings.Database == "bv_m2_test_projects");
        db = NpgsqlDataSource.Create(settings.ConnectionString);
        return new Fixture(db, TestContext.Current.CancellationToken);
    }

    private static async Task<(Receipt Delivery, Position[] Bins)> ReceiveCostLayer(
        NpgsqlDataSource db, Receipt item, string currency, decimal? totalMinor, params int[] binQuantities)
    {
        var token = TestContext.Current.CancellationToken;
        var receiving = new Receiving(db);
        Task<Receipt> Save(ReceivingCommand command) => receiving.Save(command, Guid.NewGuid(), token, priceScaleSupported: true);
        var purchase = await Save(new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = Guid.NewGuid().ToString("N"),
            Source = "Fictional project cost invoice", Currency = currency, OrderedQuantity = binQuantities.Sum(),
            PendingChargeMinor = null
        });
        var delivery = await Save(new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = purchase.Revision,
            Reference = "Fictional supplier parcel", CatalogId = item.EntityId, Quantity = binQuantities.Sum(),
            ItemCostMinor = totalMinor, AmountScaleVersion = totalMinor.HasValue ? 2 : null
        });
        var positions = new List<Position>();
        var revision = delivery.Revision;
        foreach (var quantity in binQuantities)
        {
            var code = "PC-" + Guid.NewGuid().ToString("N")[..12].ToUpperInvariant();
            var location = await new References(db).Save(new LocationCommand
            {
                CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional project cost bin"
            }, Guid.NewGuid(), token);
            var placed = await Save(new PutawayCommand
            {
                CommandId = Guid.NewGuid(), PurchaseId = purchase.EntityId, ExpectedRevision = revision,
                DeliveryId = delivery.EntityId, LocationId = location.EntityId, ConfirmedLocationCode = code,
                CatalogId = item.EntityId, Quantity = quantity
            });
            positions.Add(new Position(purchase.EntityId, location.EntityId, code, placed));
            revision = placed.Revision;
        }
        return (delivery, positions.ToArray());
    }
}
