namespace BrickVault.Api;

internal static class FulfillmentStockContract
{
    internal const string Header = "X-BrickVault-Fulfillment-Stock";

    internal static bool RequiresUpgrade(LossReceivingWorkspace workspace) =>
        workspace.Purchases.Any(p=>p.Deliveries.Concat(p.DerivedLayers ?? []).Any(d=>d.Fulfillment is not null));

    internal static RouteHandlerBuilder WithFulfillmentStock(this RouteHandlerBuilder route) =>
        route.AddEndpointFilter(async (context,next) =>
        {
            var result = await next(context);
            var http = context.HttpContext;
            var values = http.Request.Headers[Header];
            if (values.Count == 1 && values[0] == "1")
            {
                http.Response.Headers[Header] = "1";
                return result;
            }
            var requiresUpgrade = result switch
            {
                LossReceivingWorkspace receiving => RequiresUpgrade(receiving),
                StockReceiptLot lot => lot.Fulfillment is not null || lot.Events.Any(e=>e.Event.FulfillmentOrderId is not null),
                StockPositionTimeline position => position.Events.Any(e=>e.FulfillmentOrderId is not null),
                _ => false
            };
            if (requiresUpgrade) throw new Fault(426,"fulfillment_client_upgrade_required","Update Workbench to see stock in tote, parcel and carrier custody.");
            return result;
        });
}
