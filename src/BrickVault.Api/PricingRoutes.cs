namespace BrickVault.Api;

internal static class PricingRoutes
{
    internal static void Map(RouteGroupBuilder api, Pricing pricing)
    {
        var group = api.MapGroup("/pricing").AddEndpointFilter(async (context, next) =>
        {
            var http = context.HttpContext;
            ((Session)http.Items[typeof(Session)]!).RequireWorkspace(http.Request.Headers);
            return await next(context);
        });
        group.MapGet("", (Guid? after, int? limit, CancellationToken ct) => pricing.Page(after, limit ?? 25, ct));
        group.MapGet("/lots/{bindingId:guid}", (Guid bindingId, Guid? before, int? limit, CancellationToken ct) =>
            pricing.History(bindingId, before, limit ?? 25, ct));
        group.MapGet("/rules", (string currency, int? before, int? limit, CancellationToken ct) =>
            pricing.Rules(currency, before, limit ?? 25, ct));
        group.MapPost("/rules", async (HttpContext http, CancellationToken ct) =>
            await pricing.SaveRule(await Body<PricingRuleCommand>(http, ct), ct));
        group.MapPost("/lots/{bindingId:guid}/controls", async (Guid bindingId, HttpContext http, CancellationToken ct) =>
            await pricing.SaveControl(bindingId, await Body<PricingControlCommand>(http, ct), ct));
        group.MapPost("/lots/{bindingId:guid}/refresh", async (Guid bindingId, HttpContext http, CancellationToken ct) =>
            await pricing.Refresh(bindingId, await Body<PricingRefreshCommand>(http, ct), ct));
        group.MapPost("/batches", async (HttpContext http, CancellationToken ct) =>
            await pricing.Preview(await Body<PricingPreviewCommand>(http, ct), ct));
        group.MapGet("/batches/{batchId:guid}", (Guid batchId, CancellationToken ct) => pricing.Batch(batchId, ct));
        group.MapPost("/batches/{batchId:guid}/send", async (Guid batchId, HttpContext http, CancellationToken ct) =>
            await pricing.Send(batchId, await Body<PricingSendCommand>(http, ct), ct));
    }

    private static async Task<T> Body<T>(HttpContext http, CancellationToken ct) where T : class
    {
        if (!http.Request.HasJsonContentType()) throw new Fault(415, "json_required", "Use the application/json content type.");
        return await http.Request.ReadFromJsonAsync<T>(Wire.Json, ct) ?? throw Fault.Invalid();
    }
}
