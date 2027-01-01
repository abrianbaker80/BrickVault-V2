using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace BrickVault.Api;

internal static class LotOwnershipRules
{
    internal static bool SameVariant(ObservedInventoryLot lot, LotOwnershipOffer offer) =>
        SameVariant(lot, offer.Variant, offer.ItemNumber, offer.ItemType, offer.Condition,
            offer.ColorState, offer.ColorId, offer.Completeness);

    internal static bool SameVariant(ObservedInventoryLot lot, CatalogRow catalog) =>
        SameVariant(lot, catalog.Variant, catalog.ItemNumber, catalog.ItemType, catalog.Condition,
            catalog.ColorState, catalog.ColorId, catalog.Completeness);

    private static bool SameVariant(ObservedInventoryLot lot, string? variant, string itemNumber, string itemType,
        string condition, string colorState, int? colorId, string completeness) =>
        variant is null && lot.ItemNumber == itemNumber && LocalItemType(lot.ItemType) == itemType &&
        (lot.Condition switch { "N" => "new", "U" => "used", _ => null }) == condition &&
        ((colorState == "known" && colorId == lot.ColorId) ||
         (colorState == "not-applicable" && itemType == "set" && lot.ColorId == 0)) &&
        (lot.Completeness switch { "C" => "complete", "B" => "incomplete", null => "not-applicable", _ => null }) == completeness;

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

    internal static bool Covers(DateTime effectiveAt, DateTime? retiredAt, OrderLineAmendment amendment) =>
        amendment.Ordered && amendment.PreviousObservation < amendment.ChangeObservation &&
        Contains(effectiveAt, retiredAt, amendment.PreviousObservation) && Contains(effectiveAt, retiredAt, amendment.ChangeObservation);

    internal static bool CoversAcquisition(DateTime effectiveAt, DateTime? retiredAt, DateTime orderedAt, OrderLineAmendment amendment) =>
        (!amendment.IncludesOriginalLine || Contains(effectiveAt, retiredAt, orderedAt)) && Covers(effectiveAt, retiredAt, amendment);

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

internal sealed record OrderLineAmendment(DateTime PreviousObservation, DateTime ChangeObservation,
    bool IncludesOriginalLine, bool Ordered = true);

internal sealed class OrderAmendmentHistory
{
    private Dictionary<string, OrderRevisionLine> previous = [];
    private readonly Dictionary<string, OrderLineAmendment> changes = [];
    private DateTime? previousObservation;

    internal DateTime? FirstObservation { get; private set; }

    internal void Observe(DateTime observedAt, IReadOnlyList<OrderRevisionLine> lines)
    {
        FirstObservation ??= observedAt;
        if (previousObservation is DateTime from)
        {
            foreach (var line in lines)
            {
                if (!previous.TryGetValue(line.InventoryId, out var old))
                    changes[line.InventoryId] = new(from, observedAt, false, from < observedAt);
                else if (NeedsFreshBinding(old, line))
                {
                    var earlier = changes.GetValueOrDefault(line.InventoryId);
                    changes[line.InventoryId] = new(earlier?.PreviousObservation ?? from, observedAt, earlier?.IncludesOriginalLine ?? true,
                        (earlier?.Ordered ?? true) && from < observedAt && (earlier is null || earlier.ChangeObservation <= from));
                }
            }
        }
        previous = lines.ToDictionary(line => line.InventoryId);
        previousObservation = observedAt;
    }

    internal OrderLineAmendment? Change(string inventoryId) => changes.GetValueOrDefault(inventoryId);

    private static bool NeedsFreshBinding(OrderRevisionLine before, OrderRevisionLine after) =>
        after.Quantity > before.Quantity || before.ItemNumber != after.ItemNumber || before.ItemType != after.ItemType ||
        before.ColorId != after.ColorId || before.Condition != after.Condition || before.Completeness != after.Completeness ||
        before.Description != after.Description || before.CurrencyCode != after.CurrencyCode ||
        OrderSnapshot.AmountValue(before.UnitPrice) != OrderSnapshot.AmountValue(after.UnitPrice);
}
