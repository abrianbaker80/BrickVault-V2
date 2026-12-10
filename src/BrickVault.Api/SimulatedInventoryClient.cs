using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using Npgsql;

namespace BrickVault.Api;

internal sealed record ObservedInventoryLot(string InventoryId, string Scope, string ItemNumber, string ItemType,
    string Condition, string? Completeness, int ColorId, int Quantity, string Description, bool IsStockRoom, string? StockRoomId,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? UnitPrice = null)
{
    internal static ObservedInventoryLot Read(NpgsqlDataReader row, int start) => new(row.GetString(start), row.GetString(start + 1),
        row.GetString(start + 2), row.GetString(start + 3), row.GetString(start + 4), NullableText(row, start + 5),
        row.GetInt32(start + 6), row.GetInt32(start + 7), row.GetString(start + 8), row.GetString(start + 1) == "S",
        NullableText(row, start + 9), NullableText(row, start + 10));

    private static string? NullableText(NpgsqlDataReader row, int column) => row.IsDBNull(column) ? null : row.GetString(column);
}
internal sealed record ScopeObservation(List<ObservedInventoryLot> Lots, string? Failure);

internal sealed partial class SimulatedInventoryClient(int port, MarketplaceAdmission admission) : IDisposable
{
    private readonly SimulatedStoreClient client = new(port, admission);

    public void Dispose() => client.Dispose();

    internal async Task<ScopeObservation> Read(string scope, HashSet<string> earlier, CancellationToken token)
    {
        if (scope is not ("Y" or "S")) throw new ArgumentOutOfRangeException(nameof(scope));
        var (bytes, failure) = await client.Read("inventories?status=" + scope, MarketplaceCallKind.Background, token);
        return bytes is null ? new([], failure) : Decode(bytes, scope, earlier);
    }

    internal static ScopeObservation Decode(byte[] bytes, string scope, HashSet<string> earlier)
    {
        try
        {
            using var doc = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
            var root = doc.RootElement;
            if (Integer(Field(root, "meta"), "code") != 200) throw new InvalidDataException();
            var data = Field(root, "data");
            if (data.ValueKind != JsonValueKind.Array || data.GetArrayLength() > 10_000)
                throw new InvalidDataException();
            var ids = new HashSet<string>();
            var lots = new List<ObservedInventoryLot>(data.GetArrayLength());
            foreach (var row in data.EnumerateArray())
            {
                var idValue = Field(row, "inventory_id");
                if (idValue.ValueKind != JsonValueKind.Number || !idValue.TryGetInt64(out var numericId) || numericId < 1)
                    throw new InvalidDataException();
                var id = numericId.ToString(CultureInfo.InvariantCulture);
                if (!ids.Add(id) || earlier.Contains(id)) throw new InvalidDataException();
                var item = Field(row, "item");
                var stock = Field(row, "is_stock_room");
                if (stock.ValueKind is not (JsonValueKind.True or JsonValueKind.False) || stock.GetBoolean() != (scope == "S"))
                    throw new InvalidDataException();
                var room = OptionalText(row, "stock_room_id", 1);
                if (room != (scope == "S" ? "A" : null)) throw new InvalidDataException();
                var condition = Text(Field(row, "new_or_used"), 1);
                if (condition is not ("N" or "U")) throw new InvalidDataException();
                var price = OptionalText(row, "unit_price", 64);
                if (price is not null && !UnitPricePattern().IsMatch(price)) throw new InvalidDataException();
                lots.Add(new(id, scope, Text(Field(item, "no"), 128), Text(Field(item, "type"), 32), condition,
                    OptionalText(row, "completeness", 32), Integer(row, "color_id"), Integer(row, "quantity"),
                    Text(Field(row, "description"), 4096, description: true), stock.GetBoolean(), room, price));
            }
            return new(lots, null);
        }
        catch (Exception e) when (e is JsonException or InvalidDataException or InvalidOperationException)
        {
            return new([], "invalid-response");
        }
    }

    private static JsonElement Field(JsonElement obj, string key) =>
        obj.ValueKind == JsonValueKind.Object && obj.TryGetProperty(key, out var field) ? field : throw new InvalidDataException();

    private static int Integer(JsonElement obj, string key)
    {
        var value = Field(obj, key);
        return value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var n) && n >= 0 ? n : throw new InvalidDataException();
    }

    private static string Text(JsonElement value, int max, bool description = false)
    {
        if (value.ValueKind != JsonValueKind.String || value.GetString() is not { } text || text.Length > max ||
            (!description && string.IsNullOrWhiteSpace(text)) ||
            text.Any(c => char.IsControl(c) && !(description && c is '\n' or '\t' or '\r')))
            throw new InvalidDataException();
        return text;
    }

    private static string? OptionalText(JsonElement obj, string key, int max) =>
        !obj.TryGetProperty(key, out var value) || value.ValueKind == JsonValueKind.Null ? null : Text(value, max);

    [GeneratedRegex("\\A(0|[1-9][0-9]*)(\\.[0-9]+)?\\z")]
    private static partial Regex UnitPricePattern();
}
