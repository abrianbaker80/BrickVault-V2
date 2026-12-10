using System.Text.Json;
using Npgsql;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class InvoiceComponentTests
{
    private static InvoiceComponentCommand Freight(Guid purchaseId, int revision) => new()
    {
        CommandId = Guid.NewGuid(), PurchaseId = purchaseId, ExpectedRevision = revision, Currency = "KWD",
        ComponentKind = "freight", AmountMinor = 125, Source = "Fictional freight invoice, line 1"
    };

    [Fact]
    public void RequiresTheOriginalCurrencySourceAndAnExplicitIntegerOrUnknownAmount()
    {
        var request = Freight(Guid.NewGuid(), 3);
        request.Validate();
        (request with { AmountMinor = null }).Validate();
        (request with { AmountMinor = 0 }).Validate();
        Assert.NotEqual((request with { AmountMinor = 0 }).Digest(), (request with { AmountMinor = null }).Digest());
        foreach (var invalid in new[]
        {
            request with { ComponentKind = "unclassified" }, request with { AmountMinor = -1 },
            request with { AmountMinor = 100_000_001 }, request with { Currency = "kwd" },
            request with { Source = " " }, request with { Source = "page\n2" },
            request with { ExpectedRevision = int.MaxValue }
        })
            Assert.Equal("invalid_receiving", Assert.Throws<Fault>(invalid.Validate).Code);
        var json = JsonSerializer.Serialize(request, Wire.Json);
        Assert.Throws<JsonException>(() => JsonSerializer.Deserialize<InvoiceComponentCommand>(json.Replace("\"amountMinor\":125,", ""), Wire.Json));
        Assert.Throws<JsonException>(() => JsonSerializer.Deserialize<InvoiceComponentCommand>(json.Replace("\"amountMinor\":125", "\"amountMinor\":1.25"), Wire.Json));
    }

    [Fact]
    [Trait("Requires", "PostgreSQL")]
    public async Task ItemizedAmountsOnASplitPurchasePreserveReceiptCostsStockAndDraftPrices()
    {
        var cs = Environment.GetEnvironmentVariable("BV_TEST_INVOICE_DB");
        Assert.SkipWhen(string.IsNullOrEmpty(cs), "A dedicated invoice-component test database is required.");
        var options = new NpgsqlConnectionStringBuilder(cs);
        Assert.True(options.Host is "127.0.0.1" or "::1" && options.Username == "bv_api" &&
            options.Database?.StartsWith("bv_m2_test_", StringComparison.Ordinal) == true);
        await using var db = NpgsqlDataSource.Create(cs!);
        var token = TestContext.Current.CancellationToken;
        var receiving = new Receiving(db);
        var references = new References(db);
        Task<Receipt> Save(ReceivingCommand request) => receiving.Save(request, Guid.NewGuid(), token);
        async Task<LossPurchaseRow> Read(Guid purchaseId) => Assert.Single(
            (await receiving.LossSnapshot(token, true, true, true, true, invoiceComponents: true)).Purchases, p => p.Id == purchaseId);
        var key = Guid.NewGuid().ToString("N");
        var purchase = new PurchaseCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, Reference = key, Source = "Fictional supplier purchase record",
            Currency = "KWD", OrderedQuantity = 2, PendingChargeMinor = 23
        };
        var created = await Save(purchase);
        var id = created.EntityId;
        var imported = Assert.IsType<PurchaseInvoice>((await Read(id)).Invoice);
        var original = Assert.Single(imported.Components);
        Assert.Equal(("unclassified", (int?)23, purchase.Source, id, created.CommandId, created.CorrelationId, 1),
            (original.ComponentKind, original.AmountMinor, original.Source, original.Id, original.CommandId, original.CorrelationId, original.Revision));
        Assert.Equal(("23", "23"), (imported.KnownNetMinor, imported.UnappliedMinor));

        var catalog = await references.Save(new CatalogCommand
        {
            CommandId = Guid.NewGuid(), ExpectedRevision = 0, ItemType = "part", ItemNumber = key, Variant = null,
            Name = "Fictional invoice plate", ColorId = 0, ColorState = "known", Condition = "new",
            Completeness = "complete", Source = "Fictional catalog", License = "operator-owned", Mapping = "confirmed"
        }, Guid.NewGuid(), token);
        var code = "I-" + key[..10].ToUpperInvariant();
        var bin = await references.Save(new LocationCommand
        { CommandId = Guid.NewGuid(), ExpectedRevision = 0, Code = code, Name = "Fictional invoice bin" }, Guid.NewGuid(), token);
        var delivery = new DeliveryCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = id, ExpectedRevision = 1, Reference = "Parcel A",
            Quantity = 1, CatalogId = catalog.EntityId, ItemCostMinor = 2500
        };
        var first = await Save(delivery);
        await Save(delivery with { CommandId = Guid.NewGuid(), ExpectedRevision = 2, Reference = "Parcel B", ItemCostMinor = null });
        var placement = await Save(new PutawayCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = id, ExpectedRevision = 3, DeliveryId = first.EntityId,
            CatalogId = catalog.EntityId, LocationId = bin.EntityId, ConfirmedLocationCode = code, Quantity = 1
        });
        await Save(new OfferCommand
        {
            CommandId = Guid.NewGuid(), PurchaseId = id, ExpectedRevision = 4, CatalogId = catalog.EntityId,
            UnitPriceMinor = 3500, Currency = "KWD", Backing = [new(placement.EntityId, 1)]
        });
        var before = await Read(id);
        var freight = Freight(id, before.Revision);
        Assert.Equal("invoice_currency_mismatch", (await Assert.ThrowsAsync<Fault>(() => Save(freight with { Currency = "USD" }))).Code);
        Assert.Equal(before.Revision, (await Read(id)).Revision);
        var freightReceipt = Assert.Single((await Task.WhenAll(Save(freight), Save(freight))).Distinct());
        Assert.Equal("revision_conflict", (await Assert.ThrowsAsync<Fault>(() => Save(freight with { CommandId = Guid.NewGuid() }))).Code);
        Assert.Equal("command_mismatch", (await Assert.ThrowsAsync<Fault>(() => Save(freight with { AmountMinor = 126 }))).Code);
        async Task Add(string kind, int? amount, int revision, string source) => await Save(freight with
        {
            CommandId = Guid.NewGuid(), ComponentKind = kind, AmountMinor = amount, ExpectedRevision = revision, Source = source
        });
        await Add("fee", 11, 6, "Handling statement");
        await Add("discount", 3000, 7, "Supplier credit memo");
        await Add("fee", 0, 8, "Documented zero service fee");
        await Add("freight", null, 9, "Carrier confirmed amount pending");
        Assert.Equal(freightReceipt, await Save(freight));
        var after = await Read(id);
        var invoice = Assert.IsType<PurchaseInvoice>(after.Invoice);
        Assert.Equal((10, "-341", "-2841", 1, 1), (after.Revision, invoice.KnownNetMinor, invoice.UnappliedMinor,
            invoice.UnknownReceiptCount, invoice.UnknownComponentCount));
        Assert.Equal(new int?[] { 23, 125, 11, 3000, 0, null }, invoice.Components.Select(c => c.AmountMinor));
        Assert.Equal(freightReceipt.EntityId, invoice.Components[1].Id);
        Assert.Equal(freightReceipt.CorrelationId, invoice.Components[1].CorrelationId);
        Assert.Equal(freight.Source, invoice.Components[1].Source);
        Assert.Equal(before.Balances, after.Balances);
        Assert.Equal(JsonSerializer.Serialize(before.Deliveries), JsonSerializer.Serialize(after.Deliveries));
        Assert.Equal(JsonSerializer.Serialize(before.Offers), JsonSerializer.Serialize(after.Offers));
        Assert.Equal("invoice_client_upgrade_required", (await Assert.ThrowsAsync<Fault>(() => receiving.LegacySnapshot(token))).Code);
        Assert.DoesNotContain((await references.Workspace(token, allAudit: true)).Audit, a => a.CommandId == freight.CommandId);
        Assert.Contains((await references.Workspace(token, allAudit: true, acceptInvoiceComponents: true)).Audit,
            a => a.CommandId == freight.CommandId && a.Kind == "invoice-component");
        Assert.Equal("invoice-component", (await references.Diagnostic(freightReceipt.CorrelationId, token)).Kind);

        var empty = await Save(purchase with { CommandId = Guid.NewGuid(), Reference = key + "-empty", PendingChargeMinor = null });
        var none = Assert.IsType<PurchaseInvoice>((await Read(empty.EntityId)).Invoice);
        Assert.Empty(none.Components);
        Assert.Null(none.KnownNetMinor);
        Assert.Null(none.UnappliedMinor);
        var unknown = Freight(empty.EntityId, 1) with { AmountMinor = null };
        await Save(unknown);
        var unpriced = Assert.IsType<PurchaseInvoice>((await Read(empty.EntityId)).Invoice);
        Assert.Null(Assert.Single(unpriced.Components).AmountMinor);
        Assert.Equal(1, unpriced.UnknownComponentCount);
        Assert.Null(unpriced.KnownNetMinor);
        Assert.Null(unpriced.UnappliedMinor);
        await Save(Freight(empty.EntityId, 2) with { AmountMinor = 0 });
        var zero = Assert.IsType<PurchaseInvoice>((await Read(empty.EntityId)).Invoice);
        Assert.Equal(("0", "0", 1), (zero.KnownNetMinor, zero.UnappliedMinor, zero.UnknownComponentCount));

        var single = await Save(purchase with { CommandId = Guid.NewGuid(), Reference = key + "-single-receipt" });
        await Save(delivery with { CommandId = Guid.NewGuid(), PurchaseId = single.EntityId, ExpectedRevision = 1, Quantity = 2 });
        await Save(Freight(single.EntityId, 2));
        var applied = Assert.IsType<PurchaseInvoice>((await Read(single.EntityId)).Invoice);
        Assert.Equal(("2648", "23"), (applied.KnownNetMinor, applied.UnappliedMinor));
        Assert.Equal(["unclassified","freight"],applied.Components.Select(row=>row.ComponentKind));
        Assert.Equal([(int?)23,125],applied.Components.Select(row=>row.AmountMinor));
        Assert.Equal([(int?)null,125],applied.Components.Select(row=>row.AllocatedMinor));
    }
}
