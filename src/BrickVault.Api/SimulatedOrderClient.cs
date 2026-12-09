using System.Globalization;
using System.Text.Json;

namespace BrickVault.Api;

internal sealed record OrderScopeObservation(List<string>? OrderIds, string? Failure);

internal sealed class SimulatedOrderClient(int port, MarketplaceAdmission admission, MarketplaceCallKind kind = MarketplaceCallKind.Order,
    Guid? requiredStore = null) : IDisposable
{
    private readonly SimulatedStoreClient client = new(port, admission);

    public void Dispose() => client.Dispose();

    internal async Task<OrderScopeObservation> Read(bool filed, CancellationToken token)
    {
        var (bytes, failure) = await client.Read(filed ? "orders?direction=in&filed=true" : "orders?direction=in&filed=false",
            kind, token, requiredStore);
        return bytes is null ? new(null, failure) : Decode(bytes);
    }

    internal static OrderScopeObservation Decode(byte[] bytes)
    {
        var invalid = new OrderScopeObservation(null, "invalid-response");
        try
        {
            using var doc = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty("meta", out var meta) ||
                meta.ValueKind != JsonValueKind.Object || !meta.TryGetProperty("code", out var code) ||
                code.ValueKind != JsonValueKind.Number || !code.TryGetInt32(out var status) || status != 200 ||
                !root.TryGetProperty("data", out var data) || data.ValueKind != JsonValueKind.Array || data.GetArrayLength() > 10_000)
                return invalid;

            var seen = new HashSet<long>();
            var ids = new List<string>(data.GetArrayLength());
            foreach (var row in data.EnumerateArray())
            {
                if (row.ValueKind != JsonValueKind.Object || !row.TryGetProperty("order_id", out var id) ||
                    id.ValueKind != JsonValueKind.Number || !id.TryGetInt64(out var numericId) || numericId < 1 || !seen.Add(numericId))
                    return invalid;
                ids.Add(numericId.ToString(CultureInfo.InvariantCulture));
            }
            return new(ids, null);
        }
        catch (JsonException) { return invalid; }
    }
}
