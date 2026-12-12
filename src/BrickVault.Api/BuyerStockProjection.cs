namespace BrickVault.Api;

internal interface IBuyerStockProjection
{
    int? BuyerReservedQuantity { get; }
}

internal static class BuyerStockProjection
{
    internal static bool Supported(HttpRequest request) => request.Headers["X-BrickVault-Buyer-Demand"] == "1";

    internal const string Select =
        "COALESCE((SELECT quantity FROM brickvault.current_buyer_reservation_totals WHERE position_id=p.id),0) AS buyer_reserved_quantity";

    internal static int? Positive(int quantity) => quantity == 0 ? null : quantity;

    internal static RouteHandlerBuilder WithBuyerStock(this RouteHandlerBuilder route) =>
        route.AddEndpointFilter(async (context, next) =>
        {
            var result = await next(context);
            if (result is IBuyerStockProjection { BuyerReservedQuantity: > 0 } &&
                !Supported(context.HttpContext.Request))
                throw new Fault(426, "buyer_reservation_client_upgrade_required",
                    "Update Workbench to distinguish customer reservations from project holds.");
            return result;
        });
}
