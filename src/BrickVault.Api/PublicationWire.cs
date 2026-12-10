using System.Globalization;
using System.Text.Json;

namespace BrickVault.Api;

internal sealed record PublicationObservation(IReadOnlyList<PublicationListing> Listings, string? Failure, DateTime? NextEligibleAt,
    Guid? StoreId = null, long? ReceivedWrites = null);

internal sealed class PublicationWire(SimulatedStoreClient client)
{
    internal async Task<PublicationObservation> Read(CancellationToken token, MarketplaceCallKind kind = MarketplaceCallKind.Confirmation,
        Guid? expectedStore = null)
    {
        var rows = new List<PublicationListing>();
        Guid? storeId = null;
        // In this simulator an unfiltered index documents every lot identity, including unsupported scopes.
        // Ordinary Y/S observations alone cannot prove absence, deletion or a create matching group's boundaries.
        foreach (var scope in new[] { "all", "Y", "S" })
        {
            var response = await client.Send(HttpMethod.Get, scope == "all" ? "inventories" : "inventories?status=" + scope, null,
                kind, token, expectedStore ?? storeId);
            if (response.StatusCode != 200 || response.Bytes is null || response.Failure is not null)
                return new(rows, response.Failure ?? (scope == "all" ? "inventory_index_unavailable" : "inventory_scope_unavailable"),
                    response.NextEligibleAt);
            try
            {
                using var json = JsonDocument.Parse(response.Bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
                var root = json.RootElement;
                var meta = root.GetProperty("meta");
                if (meta.GetProperty("code").GetInt32() != 200) throw new InvalidDataException();
                var data = root.GetProperty("data");
                if (data.GetArrayLength() > 10000) throw new InvalidDataException();
                if (scope == "all" && !CompleteIndex(meta, data.GetArrayLength()))
                    return new(rows, "inventory_index_incomplete", null);
                var scoped = data.EnumerateArray().Select(Listing).ToArray();
                if (scoped.Select(lot => lot.InventoryId).Distinct().Count() != scoped.Length)
                    return new(rows, "duplicate_inventory_identity", null);
                if (scope == "all")
                {
                    rows.AddRange(scoped);
                    if (meta.TryGetProperty("simulator_id", out var value) && value.ValueKind == JsonValueKind.String &&
                        value.TryGetGuid(out var id) && id != Guid.Empty) storeId = id;
                    if (storeId is null || expectedStore.HasValue && expectedStore != storeId)
                        return new([], "simulator_identity_unverified", null);
                }
                else if (!scoped.Select(PublicationRules.Digest).Order().SequenceEqual(rows.Where(lot => lot.ProviderScope == scope)
                    .Select(PublicationRules.Digest).Order())) return new(rows, "inventory_coverage_changed", null);
            }
            catch (Exception error) when (error is JsonException or InvalidOperationException or InvalidDataException or
                                          KeyNotFoundException or FormatException)
            {
                return new(rows, "invalid-response", null);
            }
        }
        return new(rows.OrderBy(lot => lot.InventoryId, StringComparer.Ordinal).ToArray(), null, null, storeId);
    }

    private static bool CompleteIndex(JsonElement meta, int actual) =>
        meta.TryGetProperty("inventory_count", out var count) && count.ValueKind == JsonValueKind.Number &&
        count.TryGetInt32(out var expected) && expected == actual && meta.TryGetProperty("inventory_scopes", out var scopes) &&
        scopes.ValueKind == JsonValueKind.Array && scopes.GetArrayLength() == 6 &&
        scopes.EnumerateArray().All(scope => scope.ValueKind == JsonValueKind.String) &&
        scopes.EnumerateArray().Select(scope => scope.GetString()).ToHashSet().SetEquals(["Y", "S", "B", "C", "N", "R"]);

    internal async Task<(PublicationOutcome Outcome, DateTime? NextEligibleAt)> Write(string operation,
        PublicationListing? before, PublicationListing? desired, int? delta, Guid storeId, CancellationToken token)
    {
        var method = operation switch { "create" => HttpMethod.Post, "delete" => HttpMethod.Delete, _ => HttpMethod.Put };
        var path = before?.InventoryId is { } id ? "inventories/" + id : "inventories";
        var payload = operation == "delete" ? null : JsonSerializer.SerializeToUtf8Bytes(
            Payload(operation, before, desired!, delta), Wire.Json);
        var reply = await client.Send(method, path, payload, MarketplaceCallKind.Background, token, storeId);
        int? meta = null;
        string? returned = null;
        if (reply.Bytes is { } bytes)
        {
            try
            {
                using var doc = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
                var root = doc.RootElement;
                meta = root.GetProperty("meta").GetProperty("code").GetInt32();
                if (root.TryGetProperty("data", out var data) && data.ValueKind == JsonValueKind.Object &&
                    data.TryGetProperty("inventory_id", out var value) && value.TryGetInt64(out var numeric) && numeric > 0)
                    returned = numeric.ToString(CultureInfo.InvariantCulture);
            }
            catch (Exception e) when (e is JsonException or InvalidOperationException or FormatException or KeyNotFoundException) { }
        }
        var code = ClassifyReceipt(operation, before?.InventoryId, reply, meta, returned);
        return (new(code, reply.StatusCode, meta, reply.Sent, returned), reply.NextEligibleAt);
    }

    internal static string ClassifyReceipt(string operation, string? expectedId, MarketplaceHttpResult reply, int? meta, string? returned)
    {
        var definitive = reply.StatusCode is 400 or 401 or 403 or 404 or 409 or 412 or 422 or 429 && meta == reply.StatusCode &&
                         reply.Failure is null or "throttled";
        if (!reply.Sent) return reply.Failure ?? "not-sent";
        if (definitive) return "rejected";
        if (reply.Failure is not null) return "uncertain-response";
        var acknowledged = operation switch
        {
            "create" => reply.StatusCode == 201 && meta == 201 && returned is not null,
            "delete" => reply.StatusCode == 204 && reply.Bytes is not { Length: > 0 } && meta is null && returned is null,
            _ => reply.StatusCode == 200 && meta == 200 && returned is not null && returned == expectedId
        };
        return acknowledged ? "acknowledged" : "uncertain-response";
    }

    internal static PublicationListing Listing(JsonElement row)
    {
        var identity = row.GetProperty("inventory_id").GetInt64();
        var item = row.GetProperty("item");
        var itemNumber = RequiredText(item.GetProperty("no"), 128);
        var itemType = RequiredText(item.GetProperty("type"), 32);
        var condition = RequiredText(row.GetProperty("new_or_used"), 1);
        var completeness = row.GetProperty("completeness").GetString();
        var color = row.GetProperty("color_id").GetInt32();
        var quantity = row.GetProperty("quantity").GetInt32();
        var description = RequiredText(row.GetProperty("description"), 4096);
        var scope = RequiredText(row.GetProperty("provider_scope"), 1);
        var stockroom = row.GetProperty("is_stock_room").GetBoolean();
        var room = row.GetProperty("stock_room_id").GetString();
        if (identity <= 0 || string.IsNullOrWhiteSpace(itemNumber) || string.IsNullOrWhiteSpace(itemType) ||
            condition is not ("N" or "U") || completeness is { Length: > 32 } || color < 0 || quantity < 0 ||
            scope is not ("Y" or "S" or "B" or "C" or "N" or "R") || stockroom != (room is not null) ||
            scope == "Y" && room is not null || scope == "S" && room != "A" || scope is "B" or "C" && room != scope)
            throw new InvalidDataException();
        var remarks = RequiredText(row.GetProperty("remarks"), 4096);
        var bulk = row.GetProperty("bulk").GetInt32();
        var retain = row.GetProperty("is_retain").GetBoolean();
        var cents = Price(row.GetProperty("unit_price").GetString());
        SetContents? contents = null;
        if (itemType == "SET")
            contents = new(row.GetProperty("includes_box").GetBoolean(), row.GetProperty("includes_instructions").GetBoolean());
        var tiers = new List<PublicationTier>();
        var details = row.GetProperty("tiers");
        if (details.ValueKind != JsonValueKind.Array || details.GetArrayLength() > 3 || bulk < 1) throw new InvalidDataException();
        foreach (var entry in details.EnumerateArray())
        {
            var tierQuantity = entry.GetProperty("quantity").GetInt32();
            if (tierQuantity <= 0 || tiers.Any(tier => tier.MinimumQuantity >= tierQuantity)) throw new InvalidDataException();
            tiers.Add(new(tierQuantity, Price(entry.GetProperty("price").GetString())));
        }
        return new(identity.ToString(CultureInfo.InvariantCulture), itemNumber, itemType, condition, completeness, color, contents,
            quantity, new(description, remarks, cents, bulk, retain, room, tiers), scope);
    }

    private static int Price(string? value)
    {
        if (!decimal.TryParse(value, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var amount) ||
            amount < 0 || amount > int.MaxValue / 100m || amount * 100 != decimal.Truncate(amount * 100))
            throw new InvalidDataException();
        return (int)(amount * 100);
    }

    private static string RequiredText(JsonElement field, int limit) => field.GetString() is { } text && text.Length <= limit &&
        text.All(c => !char.IsControl(c) || c is '\r' or '\t' or '\n') ? text : throw new InvalidDataException();

    private static string Amount(int cents) => (cents / 100m).ToString("0.00", CultureInfo.InvariantCulture);

    private static Dictionary<string, object?> Payload(string operation, PublicationListing? before,
        PublicationListing desired, int? delta)
    {
        var fields = new Dictionary<string, object?>();
        if (operation == "create")
        {
            fields["item"] = new { no = desired.ItemNumber, type = desired.ItemType };
            fields["new_or_used"] = desired.Condition;
            fields["completeness"] = desired.Completeness;
            fields["color_id"] = desired.ColorId;
            fields["includes_box"] = desired.SetContents?.IncludesBox;
            fields["includes_instructions"] = desired.SetContents?.IncludesInstructions;
            fields["quantity"] = desired.Quantity;
        }
        if (delta is int change)
            fields["quantity"] = change.ToString("+0;-0;0", CultureInfo.InvariantCulture);
        var old = before?.Terms;
        var next = desired.Terms;
        if (old is null || old.Description != next.Description) fields["description"] = next.Description;
        if (old is null || old.PrivateRemarks != next.PrivateRemarks) fields["remarks"] = next.PrivateRemarks;
        if (old is null || old.UnitPriceMinor != next.UnitPriceMinor) fields["unit_price"] = Amount(next.UnitPriceMinor!.Value);
        if (old is null || old.Bulk != next.Bulk) fields["bulk"] = next.Bulk;
        if (old is null || old.Retain != next.Retain) fields["is_retain"] = next.Retain;
        if (old is null || old.StockRoomId != next.StockRoomId)
        {
            fields["is_stock_room"] = next.StockRoomId is not null;
            fields["stock_room_id"] = next.StockRoomId;
        }
        if (old is null || !old.Tiers!.SequenceEqual(next.Tiers!))
            fields["tiers"] = next.Tiers!.Select(tier => new { quantity = tier.MinimumQuantity, price = Amount(tier.UnitPriceMinor) });
        return fields;
    }
}
