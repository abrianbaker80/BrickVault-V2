namespace BrickVault.Api;

internal static class ReceiptPrecision
{
    internal const string Header = "X-BrickVault-Receipt-Precision";

    internal static bool Negotiate(HttpContext context)
    {
        if (!OfferPriceScale.Supported(context.Request.Headers) ||
            context.Request.Headers[Header] is not { Count: 1 } value || value[0] != "1") return false;
        context.Response.Headers[Header] = "1";
        return true;
    }

    internal static bool ValidVersion(int? marker, int? amount) =>
        marker is null || marker == 1 && amount.HasValue;

    // v1 recorded whole currency minor units. v2 carries item totals to
    // thousandths of the currency, including totals extended from a unit cost.
    internal static bool ValidCost(int? version, decimal? minor, bool legacy = false) =>
        minor is null ? version is null :
        minor is >= 0 and <= 100_000_000 && (version switch
        {
            null => legacy && decimal.IsInteger(minor.Value),
            1 => decimal.IsInteger(minor.Value),
            2 => decimal.IsInteger(minor.Value * 1000m),
            _ => false
        });

    internal static int DeliveryCostDigits(string currency, decimal totalMinor)
    {
        var extra = Math.Max(0, 3 - OfferPriceScale.Digits(currency));
        if (decimal.Round(totalMinor, extra) != totalMinor)
            throw new Fault(400, "invalid_delivery_cost", "Check the decimal places in the total item cost.");
        return extra;
    }

    internal static int ItemCostDigits(string currency, int quantity, decimal totalMinor)
    {
        // Modulo avoids rounding a quotient to a representable unit price.
        if (totalMinor * 1000m % (quantity * FinancialMoney.Unit(currency)) != 0)
            throw new Fault(400, "invalid_unit_cost", "Enter a cost per piece with up to three decimal places.");
        return DeliveryCostDigits(currency, totalMinor);
    }

    internal static bool Known(string? precision) => precision is "verified" or "legacy-compatible" or "invariant-zero";

    internal static void RequireClient(bool supported, string currency, decimal? raw, string? precision)
    {
        if (!supported && !OfferPriceScale.CanInterpret(currency, false) &&
            (raw is not null and not 0 || precision == "precision-unknown"))
            throw Upgrade();
    }

    internal static Fault Upgrade() => new(426, "receipt_precision_client_upgrade_required",
        "Update Workbench to review receipt and invoice amounts with their recorded currency precision.");
}
