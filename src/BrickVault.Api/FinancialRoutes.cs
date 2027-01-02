using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.Json.Serialization.Metadata;

namespace BrickVault.Api;

internal static class FinancialRoutes
{
    // A JSON number would lose significant digits when decoded by a browser. Quantities
    // and revisions stay numeric, while report money round-trips as exact decimal text.
    internal static readonly JsonSerializerOptions ReportJson = new(Wire.Json)
    {
        TypeInfoResolver = new DefaultJsonTypeInfoResolver
        {
            Modifiers = { type =>
            {
                foreach (var property in type.Properties)
                    // The raw evidence fields are bounded minor amounts used by older
                    // readers. Totals and computed values remain exact decimal strings.
                    if (property.Name is not ("recordedMinor" or "recordedItemCostMinor") &&
                        (property.PropertyType == typeof(decimal) || property.PropertyType == typeof(decimal?)))
                        property.NumberHandling = JsonNumberHandling.WriteAsString;
            } }
        }
    };

    internal static void Map(RouteGroupBuilder api, FinancialReports reports,
        Func<HttpContext, Func<FinancialSettlementCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> save,
        Func<HttpContext, Func<FinancialInvoiceCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> saveAllocation,
        Func<HttpContext, Func<FinancialInvoiceClosureCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> saveAllocationClosure)
    {
        api.MapGet("/financials", async (DateOnly from, DateOnly through, HttpContext context, CancellationToken token) =>
        {
            ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
            var report = await reports.Read(from, through, token);
            if (report.Facts.Any(row => row.FinishedPackId.HasValue)
                && context.Request.Headers["X-BrickVault-Finished-Handoff"].ToString() != "1")
                throw new Fault(426,"finished_handoff_upgrade_required","Update Workbench to review finished sales.");
            OpeningProjectCustody.Check(context, report.OpeningInventory);
            if (report.FinishedInventory?.Any(p => p.ReturnOrderId is not null) == true &&
                context.Request.Headers["X-BrickVault-Finished-Returns"].ToString() != "1")
                throw new Fault(426, "finished_returns_upgrade_required", "Update Workbench to review returned finished builds.");
            if (report.HasFinishedDispositions) FinishedDispositions.Require(context);
            if (report.FinishedInventory is { Count: > 0 }) FinishedStock.Require(context);
            if (report.FinishedInventory?.Any(p => p.ToteCode is not null) == true &&
                FinishedFulfillmentSource.Version(context, FinishedBuyer.Header) < 2) throw FinishedBuyer.Upgrade();
            if (report.FinishedInventory?.Any(p => p.ParcelLabel is not null) == true &&
                FinishedFulfillmentSource.Version(context, FinishedBuyer.Header) < 3) throw FinishedBuyer.Upgrade();
            if (report.FinishedInventory?.Any(p => p.Inspection is not null) == true) FinishedInspectionStatus.Require(context);
            return Results.Json(report, ReportJson);
        });
        api.MapPost("/financials/settlement", (HttpContext context, CancellationToken token) =>
            save(context, reports.RecordSettlement, token));
        api.MapPost("/financials/invoice-allocations", (HttpContext context, CancellationToken token) =>
            saveAllocation(context, reports.RecordInvoiceAllocation, token));
        api.MapPost("/financials/invoice-allocation-closures", (HttpContext context, CancellationToken token) =>
            saveAllocationClosure(context, reports.CloseInvoiceAllocation, token));
        api.MapGet("/financials/invoice-allocations/{commandId:guid}", (Guid commandId, HttpContext context, CancellationToken token) =>
        {
            ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
            return reports.AllocationReceipt(commandId, token);
        });
    }
}
