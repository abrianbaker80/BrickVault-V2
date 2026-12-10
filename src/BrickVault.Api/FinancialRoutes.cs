namespace BrickVault.Api;

internal static class FinancialRoutes
{
    internal static void Map(RouteGroupBuilder api, FinancialReports reports,
        Func<HttpContext, Func<FinancialSettlementCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> save,
        Func<HttpContext, Func<FinancialInvoiceCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> saveAllocation,
        Func<HttpContext, Func<FinancialInvoiceClosureCommand, Guid, CancellationToken, Task<Receipt>>,
            CancellationToken, Task<Receipt>> saveAllocationClosure)
    {
        api.MapGet("/financials", (DateOnly from, DateOnly through, HttpContext context, CancellationToken token) =>
        {
            ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
            return reports.Read(from, through, token);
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
