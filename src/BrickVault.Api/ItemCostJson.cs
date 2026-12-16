using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace BrickVault.Api;

// The request contract uses ordinary decimal notation. Reject excess precision
// before System.Decimal could round an out-of-range token to zero or a valid cost.
internal sealed class ItemCostJson : JsonConverter<decimal?>
{
    public override decimal? Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options)
    {
        if (reader.TokenType != JsonTokenType.Number ||
            (reader.HasValueSequence ? reader.ValueSequence.Length : reader.ValueSpan.Length) > 24)
            throw new JsonException();
        using var document = JsonDocument.ParseValue(ref reader);
        if (!decimal.TryParse(document.RootElement.GetRawText(),
            NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture,
            out var amount) || !decimal.IsInteger(amount * 1000m))
            throw new JsonException();
        // Canonical scale keeps command digests stable across equivalent JSON
        // encodings (0.3 and 0.30) and preserves old whole-number digests.
        return decimal.Parse(amount.ToString("0.###", CultureInfo.InvariantCulture), CultureInfo.InvariantCulture);
    }

    public override void Write(Utf8JsonWriter writer, decimal? value, JsonSerializerOptions options) =>
        writer.WriteNumberValue(value!.Value);
}

// A single delivery always fits the exact Workbench decimal range. A purchase
// can combine many deliveries, so send large fractional totals as decimal text.
internal sealed class CostSubtotalJson : JsonConverter<decimal?>
{
    public override decimal? Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options) =>
        reader.TokenType == JsonTokenType.String
            ? decimal.Parse(reader.GetString()!, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture)
            : reader.GetDecimal();

    public override void Write(Utf8JsonWriter writer, decimal? value, JsonSerializerOptions options)
    {
        var amount = value!.Value;
        if (amount >= 1_000_000_000_000m && !decimal.IsInteger(amount))
            writer.WriteStringValue(amount.ToString("0.###", CultureInfo.InvariantCulture));
        else
            writer.WriteNumberValue(amount);
    }
}
