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

    internal static bool Known(string? precision) => precision is "verified" or "legacy-compatible" or "invariant-zero";

    internal static void RequireClient(bool supported, string currency, int? raw, string? precision)
    {
        if (!supported && !OfferPriceScale.CanInterpret(currency, false) &&
            (raw is not null and not 0 || precision == "precision-unknown"))
            throw Upgrade();
    }

    internal static Fault Upgrade() => new(426, "receipt_precision_client_upgrade_required",
        "Update Workbench to review receipt and invoice amounts with their recorded currency precision.");
}
