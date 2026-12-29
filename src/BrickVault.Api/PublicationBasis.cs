using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record PublicationBasis(PublicationOffer Offer, Guid? BindingId, PublicationListing? Baseline);

internal sealed partial class LotOwnership
{
    internal static async Task<PublicationOffer?> ForPublication(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid offerId, CancellationToken token)
    {
        var candidate = await Offer(connection, tx, offerId, token);
        if (candidate is null) return null;
        var offer = candidate.Offer;
        var type = offer.ItemType switch { "minifigure" => "MINIFIG", "original-box" => "ORIGINAL_BOX", _ => offer.ItemType.ToUpperInvariant() };
        return new(offer.Id, offer.ItemNumber, type, offer.Condition == "new" ? "N" : "U",
            type != "SET" ? null : offer.Completeness switch { "complete" => "C", "incomplete" => "B", _ => null },
            offer.ColorId ?? 0, offer.SetContents, offer.BackedQuantity, offer.Currency, offer.UnitPriceMinor,
            candidate.Eligible && candidate.Current && candidate.ConfirmedOrigin && candidate.VerifiedBacking &&
            offer.PriceScaleVerified && offer.Currency == "USD" && offer.Variant is null &&
            offer.Condition is "new" or "used" && (offer.ColorState == "known" || type == "SET" && offer.ColorState == "not-applicable") &&
            (type == "SET" ? offer.Completeness is "complete" or "incomplete" : offer.Completeness == "not-applicable"),
            PublicationRules.Digest(offer), offer.BuyerDescription);
    }

    internal static async Task BindPublication(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offerId,
        Guid sweep, string inventoryId, Guid effect, CancellationToken token)
    {
        await using var ownershipGate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)");
        await ownershipGate.ExecuteNonQueryAsync(token);
        await LockPublicationOffer(connection, tx, offerId, token);
        var candidate = await Candidate(connection, tx, long.Parse(inventoryId, CultureInfo.InvariantCulture), offerId, token);
        if (candidate.SweepId != sweep || candidate.Reasons.Count != 0 || candidate.Offer is null)
            throw new Fault(409, "publication_binding_conflict", "Verified listing ownership changed during readback.");
        var binding = Guid.NewGuid();
        await using var insert = Query(connection, tx, """
            SELECT brickvault.finish_publication_binding($1,$2,$3,$4,$5,$6,$7)
            """, effect, binding, sweep, long.Parse(inventoryId, CultureInfo.InvariantCulture),
            SetContents.Parameter(candidate.Offer.SetContents), Evidence(candidate.Offer),
            Convert.FromHexString(PublicationRules.Digest(new { effect, binding, inventoryId, offerId })));
        await insert.ExecuteNonQueryAsync(token);
    }

    internal static async Task RetirePublication(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offerId,
        Guid bindingId, string inventoryId, Guid effect, CancellationToken token)
    {
        await using var ownershipGate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)");
        await ownershipGate.ExecuteNonQueryAsync(token);
        await LockPublicationOffer(connection, tx, offerId, token);
        await using var insert = Query(connection, tx, """
            SELECT brickvault.finish_publication_binding($1,$2,NULL,$3,NULL,NULL,$4)
            """, effect, bindingId, long.Parse(inventoryId, CultureInfo.InvariantCulture),
            Convert.FromHexString(PublicationRules.Digest(new { effect, bindingId, inventoryId, offerId })));
        await insert.ExecuteNonQueryAsync(token);
    }

    internal static async Task LockPublicationOffer(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offerId,
        CancellationToken token)
    {
        await using var command = Query(connection, tx, "SELECT brickvault.lock_publication_offer($1)", offerId);
        await command.ExecuteNonQueryAsync(token);
    }
}

internal static class PublicationRules
{
    internal static string Digest<T>(T value) => Convert.ToHexString(SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(value, Wire.Json))).ToLowerInvariant();

    internal static bool Same(PublicationListing? left, PublicationListing? right) => Digest(left) == Digest(right);

    internal static bool SameGroup(PublicationListing left, PublicationListing right) =>
        left.ItemNumber == right.ItemNumber && left.ItemType == right.ItemType && left.Condition == right.Condition &&
        left.ColorId == right.ColorId && left.Completeness == right.Completeness;

    internal static bool MatchesBefore(PublicationListing expected, PublicationListing actual)
    {
        if (actual.ProviderScope is not ("Y" or "S") || expected.ProviderScope != actual.ProviderScope ||
            !SameGroup(expected, actual) || expected.Quantity != actual.Quantity || expected.InventoryId != actual.InventoryId ||
            expected.SetContents != actual.SetContents || expected.Terms.StockRoomId != actual.Terms.StockRoomId)
            return false;
        var baseline = expected.Terms;
        var current = actual.Terms;
        return baseline.Description == current.Description && baseline.UnitPriceMinor == current.UnitPriceMinor &&
            (baseline.PrivateRemarks is null || baseline.PrivateRemarks == current.PrivateRemarks) &&
            (baseline.Bulk is null || baseline.Bulk == current.Bulk) && (baseline.Retain is null || baseline.Retain == current.Retain) &&
            (baseline.Tiers is null || current.Tiers is not null && baseline.Tiers.SequenceEqual(current.Tiers));
    }

    internal static bool ValidReason(string? reason) => LotOwnershipRules.IsReason(reason);

    internal static bool ValidTerms(PublicationTerms? terms) => terms is null ||
        (Text(terms.Description) && Text(terms.PrivateRemarks) && terms.UnitPriceMinor is null or > 0 &&
         terms.Bulk is null or > 0 and <= 10000 && terms.StockRoomId is null or "public" or "A" &&
         (terms.Tiers is null || terms.Tiers.Count <= 3 && terms.Tiers.All(t => t is { MinimumQuantity: > 0, UnitPriceMinor: > 0 }) &&
          terms.Tiers.Select(t => t.MinimumQuantity).SequenceEqual(terms.Tiers.Select(t => t.MinimumQuantity).Distinct().Order())));

    private static bool Text(string? value) => value is null || value.Length <= 4096 &&
        value.All(c => !char.IsControl(c) || c is '\n' or '\r' or '\t');

    internal static PublicationListing Template(PublicationOffer offer) => new(null, offer.ItemNumber, offer.ItemType,
        offer.Condition, offer.Completeness, offer.ColorId, offer.SetContents, 0,
        new("", "", offer.UnitPriceMinor, 1, false, null, []), "Y");

    internal static PublicationListing? Target(PublicationIntentCommand command, PublicationBasis basis, PublicationListing? before)
    {
        if (!basis.Offer.Eligible) throw Invalid("The offer needs verified compatible backing and USD price authority.");
        if ((command.Operation == "create") != (basis.BindingId is null))
            throw Invalid("Select an unbound offer for create, or a currently bound offer for an update.");
        if (command.Operation != "create" && before is null) throw Invalid("Complete inventory evidence is required for the bound lot.");
        var current = before ?? Template(basis.Offer);
        var patch = command.Terms;
        var terms = current.Terms;
        var quantity = current.Quantity;
        switch (command.Operation)
        {
            case "create" when command.TargetQuantity is > 0 && command.QuantityDelta is null:
                quantity = command.TargetQuantity.Value;
                if (patch?.Description is null || (basis.Offer.ItemType == "SET" && string.IsNullOrWhiteSpace(patch.Description)))
                    throw Invalid("Record the buyer-visible description before listing a set or part.");
                break;
            case "quantity" when command.QuantityDelta is not null and not 0 && command.TargetQuantity is null && patch is null:
                var resulting = (long)current.Quantity + command.QuantityDelta.Value;
                if (resulting < 0 || resulting > int.MaxValue) throw Invalid("The relative change exceeds the supported quantity.");
                quantity = (int)resulting;
                break;
            case "terms" when patch is not null && command.QuantityDelta is null && command.TargetQuantity is null:
                break;
            case "retain" when command.QuantityDelta is null && command.TargetQuantity is null && patch is null:
                terms = terms with { Retain = true, StockRoomId = "A" };
                break;
            case "withdraw" when command.QuantityDelta is null && command.TargetQuantity is null && patch is null:
                quantity = 0;
                break;
            case "delete" when current.Quantity == 0 && terms.Retain == true && terms.StockRoomId == "A" &&
                               command.QuantityDelta is null && command.TargetQuantity is null && patch is null:
                return null;
            default:
                throw Invalid("The publication intent does not match the selected operation or verified terms.");
        }
        if (quantity > basis.Offer.BackedQuantity || quantity < 0)
            throw Invalid("The publication target exceeds the offer's currently backed quantity.");
        if (patch is not null)
            terms = new(patch.Description ?? terms.Description, patch.PrivateRemarks ?? terms.PrivateRemarks,
                patch.UnitPriceMinor ?? terms.UnitPriceMinor, patch.Bulk ?? terms.Bulk, patch.Retain ?? terms.Retain,
                patch.StockRoomId == "public" ? null : patch.StockRoomId ?? terms.StockRoomId, patch.Tiers ?? terms.Tiers);
        if (basis.Offer.BuyerDescription is { } recorded && terms.Description != recorded &&
            (command.Operation is "create" or "terms" || quantity > current.Quantity))
            throw Invalid("The buyer-visible description must match the stock backing this offer.");
        return current with { Quantity = quantity, Terms = terms, ProviderScope = terms.StockRoomId is null ? "Y" : "S" };
    }

    internal static Fault Invalid(string reason) => new(409, "publication_precondition", reason);
}
