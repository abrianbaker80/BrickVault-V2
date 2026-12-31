using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed partial class ProjectHoldTests
{
    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task SelectedSetCostQuotesOnlySelectedSlotsAndKeepsInvoiceEvidenceSeparate()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var identity = Fixture.NewCatalog("Fictional set for selected costs") with { ItemType = "set" };
        var item = await fixture.Save(identity);
        var (_, bins) = await ReceiveCostLayer(db, item, "USD", 1.1m, 3);
        var source = Assert.Single(bins);
        var service = new StockPartOuts(db);
        Task<StockPartOutReview> Review(int quantity = 1, bool setCost = true) =>
            service.Review(source.Placement.EntityId, quantity, null, 25, token, priceScaleSupported: true, setCostSupported: setCost);

        var original = await Review();
        Assert.Equal(0.3m, original.SourceItemCostMinor);
        Assert.Equal(new StockPartOutSetCost("0", true), original.SetCost);
        Assert.Null((await Review(setCost: false)).SetCost);

        var freight = await SetInvoiceEntry(db, source.PurchaseId, source.Placement.Revision, "freight", 5, token);
        Assert.Equal(new StockPartOutSetCost("1", true), (await Review()).SetCost);
        Assert.Equal(new StockPartOutSetCost("3", true), (await Review(2)).SetCost);
        var discount = await SetInvoiceEntry(db, source.PurchaseId, freight.Revision, "discount", 8, token);
        Assert.Equal(new StockPartOutSetCost("-1", true), (await Review()).SetCost);
        Assert.Equal(new StockPartOutSetCost("-3", true), (await Review(3)).SetCost);
        var pending = await SetInvoiceEntry(db, source.PurchaseId, discount.Revision, "fee", null, token);
        var partial = await Review();
        Assert.Equal(new StockPartOutSetCost("-1", false), partial.SetCost);
        Assert.Equal(original.SourceItemCostMinor, partial.SourceItemCostMinor);
        Assert.Equal(pending.Revision, partial.PurchaseRevision);
        Assert.Empty(partial.PartOuts);
        Assert.Equal(3, partial.Position.Layer.Quantity);
        var unavailable = await Review(4);
        Assert.False(unavailable.SelectionAvailable);
        Assert.Null(unavailable.SourceItemCostMinor);
        Assert.Null(unavailable.SetCost);
        await fixture.Save(identity with { Id = item.EntityId, ExpectedRevision = item.Revision, CommandId = Guid.NewGuid(),
            Name = "Revised fictional set" });
        Assert.Null((await Review()).SetCost);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    [Trait("Requires", "PostgreSQL")]
    public async Task SelectedSetCostFollowsOriginalSlotsAndDerivedInvoiceCoverage(bool known)
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var original = await fixture.Save(Fixture.NewCatalog("Fictional parent set") with { ItemType = "set" });
        var output = await fixture.Save(Fixture.NewCatalog("Fictional derived set") with { ItemType = "set" });
        var (_, bins) = await ReceiveCostLayer(db, original, "USD", known ? 1.1m : null, 3);
        var source = Assert.Single(bins);
        var service = new StockPartOuts(db);
        var input = new StockPartOutCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = source.PurchaseId, ExpectedRevision = source.Placement.Revision,
            SourcePositionId = source.Placement.EntityId, SourceLocationId = source.LocationId, ConfirmedSourceLocationCode = source.Code,
            SourceCatalogId = original.EntityId, SourceCatalogRevision = original.Revision, Quantity = 1,
            Reason = "Fictional set separated with a documented monetary residual", ResidualItemCostMinor = known ? 0.1m : null,
            PhysicalResiduals = [], Outputs = [new(Guid.NewGuid(), output.EntityId, output.Revision, source.LocationId,
                source.Code, 1, known ? 0.2m : null, "stock", new SetContents(true, false))]
        };
        var transformed = await service.Save(input, Guid.NewGuid(), token);
        var evidence = await service.Evidence(source.Placement.EntityId, transformed.EntityId, null, null, 25, null, 25, token,
            priceScaleSupported: true);
        var child = Assert.Single(evidence.Outputs);
        var freight = await SetInvoiceEntry(db, source.PurchaseId, transformed.Revision, "freight", 11, token);
        Task<StockPartOutReview> Review(Guid position) => service.Review(position, 1, null, 25, token,
            priceScaleSupported: true, setCostSupported: true);

        // The transformation spent slot 0. The remaining set uses slot 1, which carries 4 of the 11 minor units.
        var parentReview = await Review(source.Placement.EntityId);
        Assert.Equal(known ? 0.4m : (decimal?)null, parentReview.SourceItemCostMinor);
        Assert.Equal(new StockPartOutSetCost("4", true), parentReview.SetCost);
        var childReview = await Review(child.PositionId);
        Assert.Equal(known ? 0.2m : (decimal?)null, childReview.SourceItemCostMinor);
        // With a known split, the child inherits two of slot 0's three minor units; one stays with the residual.
        // An unknown split cannot transfer the charge to the child.
        Assert.Equal(new StockPartOutSetCost(known ? "2" : "0", known), childReview.SetCost);

        await SetInvoiceEntry(db, source.PurchaseId, freight.Revision, "fee", null, token);
        Assert.Equal(new StockPartOutSetCost("4", false), (await Review(source.Placement.EntityId)).SetCost);
        Assert.Equal(new StockPartOutSetCost(known ? "2" : "0", false), (await Review(child.PositionId)).SetCost);
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task SelectedSetCostFlagsKnownUnallocatedInvoiceResidual()
    {
        await using var fixture = OpenMaterialCostFixture(out var db);
        var token = TestContext.Current.CancellationToken;
        var item = await fixture.Save(Fixture.NewCatalog("Fictional set in a partial supplier receipt") with { ItemType = "set" });
        var code = "SI-" + Guid.NewGuid().ToString("N")[..12].ToUpperInvariant();
        var location = await new References(db).Save(new LocationCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional supplier storage"
        }, Guid.NewGuid(), token);
        var receiving = new Receiving(db);
        Task<Receipt> Save(ReceivingCommand request) => receiving.Save(request, Guid.NewGuid(), token, priceScaleSupported: true);
        var purchase = await Save(new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = code, Source = "Fictional supplier",
            Currency = "USD", OrderedQuantity = 4, PendingChargeMinor = null
        });
        var delivery = await Save(new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = purchase.Revision, PurchaseId = purchase.EntityId,
            Reference = "Three of four sets", Quantity = 3, CatalogId = item.EntityId, ItemCostMinor = 120m, AmountScaleVersion = 2
        });
        var position = await Save(new PutawayCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = delivery.Revision, PurchaseId = purchase.EntityId,
            DeliveryId = delivery.EntityId, CatalogId = item.EntityId, LocationId = location.EntityId,
            ConfirmedLocationCode = code, Quantity = 3
        });
        var charge = await SetInvoiceEntry(db, purchase.EntityId, position.Revision, "freight", 11, token);
        var service = new StockPartOuts(db);
        Task<StockPartOutReview> Review() => service.Review(position.EntityId, 1, null, 25, token,
            priceScaleSupported: true, setCostSupported: true);

        Assert.Equal(new StockPartOutSetCost("0", false), (await Review()).SetCost);
        await new FinancialReports(db).RecordInvoiceAllocation(new FinancialInvoiceCommand(Guid.NewGuid(), charge.EntityId,
            delivery.EntityId, charge.Revision, 6, "Fictional allocation while the last carton is outstanding"), Guid.NewGuid(), token);
        var partial = await Review();
        Assert.Equal(new StockPartOutSetCost("2", false), partial.SetCost);
        Assert.Equal(40m, partial.SourceItemCostMinor);
    }

    private static Task<Receipt> SetInvoiceEntry(NpgsqlDataSource db, Guid purchaseId, int revision, string kind,
        int? amount, CancellationToken token) => new Receiving(db).Save(new InvoiceComponentCommand
    {
        CommandId = Guid.NewGuid(), PurchaseId = purchaseId, ExpectedRevision = revision, Currency = "USD",
        ComponentKind = kind, AmountMinor = amount, Source = "Fictional late set invoice"
    }, Guid.NewGuid(), token);
}
