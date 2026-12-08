using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace BrickVault.Api;

internal static class LotOwnershipRules
{
    internal static bool SameVariant(ObservedInventoryLot lot, LotOwnershipOffer offer) =>
        offer.Variant is null && lot.ItemNumber == offer.ItemNumber && LocalItemType(lot.ItemType) == offer.ItemType &&
        (lot.Condition switch { "N" => "new", "U" => "used", _ => null }) == offer.Condition &&
        ((offer.ColorState == "known" && offer.ColorId == lot.ColorId) ||
         (offer.ColorState == "not-applicable" && offer.ItemType == "set" && lot.ColorId == 0)) &&
        (lot.Completeness switch { "C" => "complete", "B" => "incomplete", null => "not-applicable", _ => null }) == offer.Completeness;

    private static string? LocalItemType(string kind) => kind switch
    {
        "PART" => "part", "SET" => "set", "MINIFIG" => "minifigure", "BOOK" => "book", "GEAR" => "gear",
        "INSTRUCTION" => "instruction", "ORIGINAL_BOX" => "original-box", "CATALOG" => "catalog", _ => null
    };

    internal static bool SameOrderTerms(OrderRevisionLine line, ObservedInventoryLot lot) =>
        line.InventoryId == lot.InventoryId && line.ItemNumber == lot.ItemNumber && line.ItemType == lot.ItemType &&
        line.Condition == lot.Condition && line.ColorId == lot.ColorId && line.Completeness == lot.Completeness &&
        line.Description == lot.Description;

    internal static bool ConfirmsSetContents(LotOwnershipOffer offer, SetContents? observed) => offer.ItemType == "set"
        ? observed is not null && observed == offer.SetContents : observed is null && offer.SetContents is null;

    internal static bool Contains(DateTime effectiveAt, DateTime? retiredAt, DateTime orderedAt) =>
        effectiveAt <= orderedAt && (retiredAt is null || orderedAt < retiredAt.Value);

    internal static (DateTime? Date, string? Reason) OrderTime(string? claimed, DateTime observedAt)
    {
        if (!DateTimeOffset.TryParse(claimed, CultureInfo.InvariantCulture, DateTimeStyles.None, out var date))
            return (null, "order_time_unknown");
        var utc = date.UtcDateTime;
        return utc > observedAt ? (null, "order_time_unverified") : (utc, null);
    }

    internal static byte[] Digest<T>(string scope, T body) =>
        SHA256.HashData(Encoding.UTF8.GetBytes(scope + "\n" + JsonSerializer.Serialize(body, Wire.Json)));

    internal static bool IsToken(string? value) => value is { Length: 64 } && value.All(char.IsAsciiHexDigitUpper);
    internal static bool IsReason(string? value) => value is { Length: > 0 and <= 200 } && value.Trim() == value && !value.Any(char.IsControl);
}
