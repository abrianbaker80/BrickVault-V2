using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace BrickVault.Api;

internal sealed record OrderHeaderResponse(int SimulatorRevision, int BatchCount, OrderHeader Header, ShipmentRead? Shipment = null,OrderStoreRead? Store = null);
internal sealed class OrderPayloadFault(string reason, int? observedRevision = null) : Exception
{
    internal string Reason { get; } = reason;
    internal int? ObservedRevision { get; } = observedRevision;
}

internal sealed partial class SimulatedOrderDetailClient(int port, MarketplaceAdmission admission) : IDisposable
{
    private const int MaxLots = 10_000;
    private readonly SimulatedStoreClient client = new(port, admission);

    public void Dispose() => client.Dispose();

    internal async Task<OrderReadResult> Read(long orderId, Func<int, CancellationToken, Task> recordHeader, CancellationToken token,Guid? requiredStore=null)
    {
        var path = "orders/" + orderId.ToString(CultureInfo.InvariantCulture);
        var (headerBytes, headerFailure) = await client.Read(path, MarketplaceCallKind.Order, token,requiredStore);
        if(headerFailure=="simulator_identity_unverified")return new(null,"coherence","shipment-store-unverified");
        if (headerBytes is null) return new(null, "header", headerFailure);
        OrderHeaderResponse header;
        try { header = DecodeHeader(headerBytes, orderId,requiredStore); }
        catch (OrderPayloadFault fault)
        {
            if(fault.Reason=="shipment-store-unverified")return new(null,"coherence",fault.Reason);
            if (fault.ObservedRevision is int observed) await recordHeader(observed, token);
            return new(null, "header", fault.Reason, fault.ObservedRevision);
        }

        await recordHeader(header.SimulatorRevision, token);
        var (itemBytes, itemFailure) = await client.Read(path + "/items", MarketplaceCallKind.Order, token,requiredStore);
        if(itemFailure=="simulator_identity_unverified")return new(null,"coherence","shipment-store-unverified",header.SimulatorRevision);
        if (itemBytes is null) return new(null, "items", itemFailure, header.SimulatorRevision);
        return DecodeItems(itemBytes, orderId, header,requiredStore);
    }

    internal static OrderHeaderResponse DecodeHeader(byte[] bytes, long orderId,Guid? requiredStore=null)
    {
        int? observed = null;
        try
        {
            using var json = Parse(bytes);
            var (version, meta, data) = Envelope(json.RootElement, orderId);
            var provenance=StoreRead(meta);
            if(requiredStore.HasValue && provenance?.StoreId!=requiredStore)throw new OrderPayloadFault("shipment-store-unverified");
            if (DataId(data, "order_id") != orderId) throw new OrderPayloadFault("mismatched-order");
            observed = version;
            var header=DecodeHeaderData(data, version, Integer(meta, "simulator_batch_count")) with {Store=provenance};
            if(header.Header.Status!="SHIPPED" || header.Store is not {} store ||
                !data.TryGetProperty("shipping",out var shipping) || shipping.ValueKind!=JsonValueKind.Object ||
                !shipping.TryGetProperty("tracking_no",out var tracking) || tracking.ValueKind!=JsonValueKind.String ||
                string.IsNullOrWhiteSpace(tracking.GetString()))return header;
            return header with { Shipment=new(store,tracking.GetString()!) };
        }
        catch (OrderPayloadFault fault) when (observed is not null) { throw new OrderPayloadFault(fault.Reason, observed); }
        catch (JsonException) { throw new OrderPayloadFault("invalid-response", observed); }
    }

    // Older simulator snapshots remain valid for ordinary collection. Only a coherent
    // commissioned store and resource token can witness a locally originated shipment.
    private static OrderStoreRead? StoreRead(JsonElement meta)
    {
        if(!meta.TryGetProperty("simulator_id",out var id) || id.ValueKind!=JsonValueKind.String ||
            !id.TryGetGuid(out var store) || store==Guid.Empty ||
            !meta.TryGetProperty("simulator_order_token",out var field) || field.ValueKind!=JsonValueKind.String)return null;
        var token=field.GetString();
        return token is {Length:64} && token.All(char.IsAsciiHexDigitLower) ? new(store,token) : null;
    }

    private static OrderHeaderResponse DecodeHeaderData(JsonElement data, int version, int batches)
    {
        var status = Text(Field(data, "status"), 40);
        if (!CodePattern().IsMatch(status)) throw Invalid();
        var total = Integer(data, "total_count");
        var lots = Integer(data, "unique_count");
        if (lots > MaxLots || lots > total) throw new OrderPayloadFault("count-mismatch");
        if (batches > lots || (batches == 0 && lots > 0)) throw new OrderPayloadFault("incomplete-batches");
        var date = OptionalText(data, "date_ordered", 64);
        if (date is not null && (!DatePattern().IsMatch(date) ||
            !DateTimeOffset.TryParse(date, CultureInfo.InvariantCulture, DateTimeStyles.None, out _))) throw Invalid();
        var cost = Field(data, "cost");
        if (cost.ValueKind is not (JsonValueKind.Undefined or JsonValueKind.Null or JsonValueKind.Object)) throw Invalid();
        if (Present(cost, "grand_total") && Present(cost, "grandtotal")) throw Invalid();
        return new(version, batches, new(status, total, lots, date,
            new(Currency(cost), Amount(cost, "subtotal"), Amount(cost, Present(cost, "grandtotal") ? "grandtotal" : "grand_total"),
                Amount(cost, "shipping"), Amount(cost, "insurance"), Amount(cost, "etc1"), Amount(cost, "etc2"),
                Amount(cost, "credit"), Amount(cost, "coupon")), ReadFulfillmentTerms(data)));
    }

    private static FulfillmentTerms ReadFulfillmentTerms(JsonElement data)
    {
        var shipping = OptionalObject(data, "shipping");
        var address = OptionalObject(shipping, "address");
        var name = OptionalObject(address, "name");
        var payment = OptionalObject(data, "payment");
        var paidAt = OptionalText(payment, "date_paid", 64);
        if (paidAt is not null && (!DatePattern().IsMatch(paidAt) ||
            !DateTimeOffset.TryParse(paidAt, CultureInfo.InvariantCulture, DateTimeStyles.None, out _))) throw Invalid();
        // Keep the provider's multiline text intact, including incomplete addresses for operator review.
        // Buyer account details, email, arbitrary notes and account/payment identifiers are outside this record.
        return new(OptionalText(shipping, "method", 256, true),
            new(OptionalText(name, "full", 256, true), OptionalText(address, "full", 2048, true),
                OptionalText(address, "country_code", 16, true)),
            OptionalText(payment, "method", 256, true), OptionalText(payment, "status", 64, true),
            Currency(payment), paidAt);
    }

    private static JsonElement OptionalObject(JsonElement parent, string name)
    {
        var value = Field(parent, name);
        return value.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null or JsonValueKind.Object ? value : throw Invalid();
    }

    internal static OrderReadResult DecodeItems(byte[] bytes, long orderId, OrderHeaderResponse header,Guid? requiredStore=null)
    {
        int? observed = null;
        try
        {
            using var json = Parse(bytes);
            var (version, meta, data) = Envelope(json.RootElement, orderId);
            var itemsStore=StoreRead(meta);
            if(requiredStore.HasValue && (header.Store?.StoreId!=requiredStore || itemsStore!=header.Store))
                return new(null,"coherence","shipment-store-unverified",header.SimulatorRevision,version);
            // Items carry their identity in the envelope. Any explicit row identity must agree,
            // even when a different field or batch would fail validation first.
            CheckItemOrderIds(data, orderId);
            observed = version;
            var batches = Integer(meta, "simulator_batch_count");
            if (data.ValueKind != JsonValueKind.Array) throw Invalid();
            if (data.GetArrayLength() != batches) throw new OrderPayloadFault("incomplete-batches");

            var lots = new SortedDictionary<long, OrderRevisionLine>();
            long quantity = 0;
            var batchIndex = 0;
            foreach (var batch in data.EnumerateArray())
            {
                batchIndex++;
                if (batch.ValueKind != JsonValueKind.Array || batch.GetArrayLength() == 0)
                    throw new OrderPayloadFault("incomplete-batches");
                if (batch.GetArrayLength() > MaxLots - lots.Count) throw new OrderPayloadFault("count-mismatch");
                var lineIndex = 0;
                foreach (var row in batch.EnumerateArray())
                {
                    lineIndex++;
                    if (row.ValueKind != JsonValueKind.Object) throw Invalid();
                    var id = DataId(row, "inventory_id") ?? throw new OrderPayloadFault("ambiguous-lot");
                    if (lots.ContainsKey(id)) throw new OrderPayloadFault("ambiguous-lot");
                    var condition = Text(Field(row, "new_or_used"), 1);
                    if (condition is not ("N" or "U")) throw Invalid();
                    var count = Integer(row, "quantity", minimum: 1);
                    var item = Field(row, "item");
                    var itemType = Text(Field(item, "type"), 32);
                    if (!CodePattern().IsMatch(itemType)) throw Invalid();
                    lots.Add(id, new(id.ToString(CultureInfo.InvariantCulture), Text(Field(item, "no"), 128), itemType,
                        Integer(row, "color_id"), count, condition, OptionalText(row, "completeness", 32),
                        OptionalText(row, "description", 4096, description: true), Amount(row, "unit_price"), Currency(row), batchIndex, lineIndex));
                    quantity += count;
                }
            }
            if (version != header.SimulatorRevision)
                return new(null, "coherence", "incoherent-revision", header.SimulatorRevision, version);
            if (batches != header.BatchCount) throw new OrderPayloadFault("incomplete-batches");
            if (lots.Count != header.Header.UniqueCount || quantity != header.Header.TotalCount) throw new OrderPayloadFault("count-mismatch");
            var shipment=header.Shipment is {} evidence && evidence.Store==itemsStore ? evidence : null;
            return new(new(version, batches, header.Header, lots.Values.ToArray()), null, null, version, version,shipment);
        }
        catch (OrderPayloadFault fault) { return new(null, "items", fault.Reason, header.SimulatorRevision, observed); }
        catch (JsonException) { return new(null, "items", "invalid-response", header.SimulatorRevision, observed); }
    }

    private static JsonDocument Parse(byte[] bytes)
    {
        try { return JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 }); }
        // Duplicate-key validation decodes property names and rejects invalid UTF-16 escapes here.
        catch (InvalidOperationException) { throw Invalid(); }
    }

    private static void CheckItemOrderIds(JsonElement data, long orderId)
    {
        if (data.ValueKind != JsonValueKind.Array) return;
        foreach (var batch in data.EnumerateArray())
        {
            if (batch.ValueKind != JsonValueKind.Array) continue;
            foreach (var row in batch.EnumerateArray())
            {
                if (Present(row, "order_id") && DataId(row, "order_id") != orderId)
                    throw new OrderPayloadFault("mismatched-order");
            }
        }
    }

    private static (int Version, JsonElement Meta, JsonElement Data) Envelope(JsonElement root, long orderId)
    {
        var meta = Field(root, "meta");
        if (Integer(meta, "code") != 200) throw Invalid();
        if (DataId(meta, "simulator_order_id") != orderId) throw new OrderPayloadFault("mismatched-order");
        var version = Integer(meta, "simulator_revision", minimum: 1);
        return (version, meta, Field(root, "data"));
    }

    private static JsonElement Field(JsonElement parent, string name) =>
        parent.ValueKind == JsonValueKind.Object && parent.TryGetProperty(name, out var value) ? value : default;

    private static bool Present(JsonElement parent, string name) => Field(parent, name).ValueKind != JsonValueKind.Undefined;

    private static int Integer(JsonElement parent, string name, int minimum = 0) =>
        Field(parent, name) is { ValueKind: JsonValueKind.Number } value && value.TryGetInt32(out var number) && number >= minimum
            ? number : throw Invalid();

    private static long? DataId(JsonElement parent, string name) =>
        Field(parent, name) is { ValueKind: JsonValueKind.Number } value && value.TryGetInt64(out var number) && number > 0 ? number : null;

    private static string Text(JsonElement value, int max, bool description = false)
    {
        if (value.ValueKind != JsonValueKind.String) throw Invalid();
        string? text;
        try { text = value.GetString(); }
        catch (InvalidOperationException) { throw Invalid(); }
        return text is not null && text.Length <= max && (description || !string.IsNullOrWhiteSpace(text)) &&
            !text.Any(c => char.IsControl(c) && !(description && c is '\n' or '\r' or '\t')) ? text : throw Invalid();
    }

    private static string? OptionalText(JsonElement parent, string name, int max, bool description = false) =>
        Field(parent, name) is { ValueKind: JsonValueKind.Undefined or JsonValueKind.Null } ? null : Text(Field(parent, name), max, description);

    private static string? Amount(JsonElement parent, string name)
    {
        var amount = OptionalText(parent, name, 64);
        return amount is null || AmountPattern().IsMatch(amount) ? amount : throw Invalid();
    }

    private static string? Currency(JsonElement parent)
    {
        var currency = OptionalText(parent, "currency_code", 3);
        return currency is null || (currency.Length == 3 && currency.All(c => c is >= 'A' and <= 'Z')) ? currency : throw Invalid();
    }

    private static OrderPayloadFault Invalid() => new("invalid-response");

    [GeneratedRegex("\\A[A-Z][A-Z0-9_-]*\\z")]
    private static partial Regex CodePattern();
    [GeneratedRegex("\\A-?(0|[1-9][0-9]*)(\\.[0-9]+)?\\z")]
    private static partial Regex AmountPattern();
    [GeneratedRegex("\\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\\.[0-9]{1,7})?(Z|[+-][0-9]{2}:[0-9]{2})\\z")]
    private static partial Regex DatePattern();
}
