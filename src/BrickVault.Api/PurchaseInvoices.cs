using System.Globalization;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record InvoiceComponentCommand : PurchaseChange
{
    [JsonIgnore]
    public override string Kind => "invoice-component";
    public required string ComponentKind { get; init; }
    public required int? AmountMinor { get; init; }
    public required string Currency { get; init; }
    public required string Source { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public int? AmountScaleVersion { get; init; }

    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public DateOnly? EffectiveDate { get; init; }

    protected override bool Valid() => ValidParent && ExpectedRevision < int.MaxValue &&
        ComponentKind is "freight" or "fee" or "discount" && Money(AmountMinor) &&
        CurrencyCode(Currency) && Text(Source, 160) && ReceiptPrecision.ValidVersion(AmountScaleVersion, AmountMinor) &&
        (EffectiveDate is not { } date || date.Year >= 1900 && date <= DateOnly.FromDateTime(DateTime.UtcNow));
}

internal sealed record InvoiceComponentRow(Guid Id, Guid CommandId, Guid CorrelationId, int Revision,
    DateTime RecordedAt, string ComponentKind, int? AmountMinor, string Source,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? AllocatedMinor = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? AmountPrecision = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] DateOnly? EffectiveDate = null);

internal sealed record PurchaseInvoice(IReadOnlyList<InvoiceComponentRow> Components, string? KnownNetMinor,
    string? UnappliedMinor, int UnknownReceiptCount, int UnknownComponentCount)
{
    internal static PurchaseInvoice From(IReadOnlyList<InvoiceComponentRow> components,
        IReadOnlyList<LossDeliveryRow> supplier, decimal? knownItemCost, bool priceScaleSupported)
    {
        long? recorded = null;
        long? unapplied = null;
        foreach (var row in components)
        {
            if (ReceiptPrecision.Known(row.AmountPrecision) && row.AmountMinor is int amount)
            {
                var signed = row.ComponentKind == "discount" ? -amount : amount;
                recorded = recorded.GetValueOrDefault() + signed;
                unapplied = unapplied.GetValueOrDefault() + signed - row.AllocatedMinor.GetValueOrDefault();
            }
        }
        decimal? net = knownItemCost.HasValue || recorded.HasValue
            ? knownItemCost.GetValueOrDefault() + recorded.GetValueOrDefault() : null;
        return new(priceScaleSupported ? components : components.Select(row => row with { AmountPrecision = null }).ToList(),
            net?.ToString("0.###", CultureInfo.InvariantCulture), unapplied?.ToString(CultureInfo.InvariantCulture),
            supplier.Count(row => !ReceiptPrecision.Known(row.ItemCostPrecision)),
            components.Count(row => !ReceiptPrecision.Known(row.AmountPrecision)));
    }
}

internal static class PurchaseInvoices
{
    internal const string Header = "X-BrickVault-Invoice-Components";
    internal const string AllocationHeader = "X-BrickVault-Invoice-Allocation";
    internal static bool Negotiate(HttpContext context)
    {
        var values = context.Request.Headers[Header];
        if (values.Count != 1 || values[0] != "1") return false;
        context.Response.Headers[Header] = "1";
        return true;
    }

    internal static bool NegotiateAllocation(HttpContext context)
    {
        var values = context.Request.Headers[AllocationHeader];
        if (values.Count != 1 || values[0] != "1") return false;
        context.Response.Headers[AllocationHeader] = "1";
        return true;
    }

    internal static Fault Upgrade() => new(426, "invoice_client_upgrade_required",
        "Update Workbench to see the invoice entries and unapplied amount for these purchases.");

    internal static async Task<ILookup<Guid, InvoiceComponentRow>?> Read(NpgsqlConnection connection,
        NpgsqlTransaction tx, bool supported, bool allocations, CancellationToken token)
    {
        if (!supported)
        {
            await using var check = Query(connection, tx, "SELECT EXISTS (SELECT 1 FROM brickvault.purchase_invoice_components)");
            if ((bool)(await check.ExecuteScalarAsync(token))!) throw Upgrade();
            return null;
        }
        var rows = await Rows(connection, tx, """
            SELECT i.purchase_id,i.id,i.command_id,c.correlation_id,c.revision,a.occurred_at,
                i.component_kind,i.amount_minor,i.source,nullif(r.amount_minor-r.residual_minor,0)::integer,r.amount_precision,i.effective_date
            FROM (
                SELECT purchase_id,id,command_id,component_kind,amount_minor,source,effective_date FROM brickvault.purchase_invoice_components
                UNION ALL
                SELECT id,id,command_id,'unclassified',pending_charge_minor,source,NULL::date FROM brickvault.purchases
                WHERE pending_charge_minor IS NOT NULL
            ) i JOIN brickvault.commands c USING(command_id) JOIN brickvault.audit a USING(command_id)
            JOIN brickvault.financial_invoice_residuals r ON r.id=i.id
            ORDER BY i.purchase_id,c.revision
            """, r => (PurchaseId: r.GetGuid(0), Row: new InvoiceComponentRow(r.GetGuid(1), r.GetGuid(2),
                r.GetGuid(3), r.GetInt32(4), r.GetDateTime(5), r.GetString(6), Optional<int>(r,7), r.GetString(8),
                Optional<int>(r,9),r.GetString(10),Optional<DateOnly>(r,11))), token);
        if (!allocations && rows.Any(row=>row.Row.AllocatedMinor.HasValue || row.Row.EffectiveDate.HasValue))
            throw new Fault(426,"invoice_allocation_client_upgrade_required",
                "Update Workbench to review supplier invoice dates, allocations and unapplied amounts.");
        return rows.ToLookup(entry => entry.PurchaseId, entry => entry.Row);
    }
}
