using System.Globalization;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedValueCost(string Currency, string? KnownItemMinor, string? AdjustmentMinor, bool Complete);
internal sealed record FinishedValue(Guid PositionId, Guid ProjectId, string ProjectName, string BinCode,
    CatalogRow Catalog, IReadOnlyList<FinishedValueCost> Costs,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedInspectionStatus? Inspection,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDispositionStatus? Disposition = null);

internal sealed partial class BuildProjects
{
    // An unknown share remains visible without erasing known components in the same currency.
    private sealed record FinishedCurrency(string Currency, decimal? Items, decimal? Adjustments,
        bool ItemsComplete, bool ChargesComplete)
    {
        internal FinishedValueCost Report() => new(Currency,
            Items?.ToString("0.###", CultureInfo.InvariantCulture),
            Adjustments?.ToString("0", CultureInfo.InvariantCulture), ItemsComplete && ChargesComplete);
    }

    private sealed record ValuedPosition(Guid PositionId, Guid ProjectId, string ProjectName, string BinCode,
        CatalogRow Catalog, Guid LocationId, short? SetContents, bool ExportCatalog, FinishedCurrency[] Costs,
        FinishedInspectionStatus? Inspection, FinishedDispositionStatus? Disposition)
    {
        internal Task ExportRow(ReconciledCsv csv, FinishedCurrency? cost, bool physical, CancellationToken token)
        {
            var precision = cost is null ? "mixed-currencies" : cost.ItemsComplete ? "verified"
                : cost.Items.HasValue ? "partial-material-cost" : "unknown-material-cost";
            return csv.Detail(cost?.Currency, [
                null, null, null, null, PositionId, null, LocationId, BinCode, Catalog.Id, Catalog.Revision,
                ExportCatalog, ExportCatalog ? Catalog.ItemType : null, ExportCatalog ? Catalog.ItemNumber : null,
                ExportCatalog ? Catalog.Variant : null, ExportCatalog ? Catalog.ColorId : null,
                ExportCatalog ? Catalog.ColorState : null, ExportCatalog ? Catalog.Condition : null,
                ExportCatalog ? Catalog.Completeness : null,
                SetContents.HasValue ? (SetContents.Value & 1) != 0 : null,
                SetContents.HasValue ? (SetContents.Value & 2) != 0 : null,
                physical ? 1 : 0, 0, 0, 0, physical && Disposition?.State == "quarantined" ? 1 : 0,
                cost?.Items, cost?.Adjustments, cost?.ChargesComplete, precision,
                physical && cost?.ItemsComplete == true ? 1 : 0,
                physical ? "project-output" : "project-output-cost", null, null,
                physical ? Inspection?.Version : null, physical ? Inspection?.StockRevision : null,
                physical ? Inspection?.CountedQuantity : null, physical ? Inspection?.Assessment : null,
                physical ? Inspection?.ReviewRequired : null, physical ? Inspection?.Current : null,
                Disposition?.State, Disposition?.CommandId, Disposition?.LossId
            ], token);
        }
    }

    internal static async Task<List<FinishedValue>> FinishedValues(NpgsqlConnection connection, NpgsqlTransaction tx,
        CancellationToken token)
    {
        var values = new List<FinishedValue>();
        await foreach (var p in ReadFinishedValues(connection, tx, token))
            values.Add(new(p.PositionId, p.ProjectId, p.ProjectName, p.BinCode, p.Catalog, p.Costs.Select(c => c.Report()).ToArray(), p.Inspection, p.Disposition));
        return values;
    }

    internal static async Task ExportFinishedPositions(NpgsqlConnection connection, NpgsqlTransaction tx,
        ReconciledCsv csv, CancellationToken token)
    {
        await foreach (var p in ReadFinishedValues(connection, tx, token))
        {
            // A mixed-currency unit has no single currency for its physical row.
            // Its separate monetary rows contribute zero units to each currency control.
            if (p.Costs.Length > 1) await p.ExportRow(csv, null, true, token);
            foreach (var cost in p.Costs)
                await p.ExportRow(csv, cost, p.Costs.Length == 1, token);
        }
    }

    private static async IAsyncEnumerable<ValuedPosition> ReadFinishedValues(NpgsqlConnection connection,
        NpgsqlTransaction tx, [EnumeratorCancellation] CancellationToken token)
    {
        await using var query = Query(connection, tx, """
        WITH RECURSIVE stock AS MATERIALIZED (
            SELECT s.position_id,s.location_id,o.catalog,o.catalog_id,o.catalog_revision,o.set_contents,u.project_id,plan.name,
                   o.inspection_version,o.inspection_stock_revision,o.counted_quantity,o.assessment,o.review_required,o.revision,
                   o.disposition_state,o.disposition_revision,o.disposition_id,o.loss_id
            FROM brickvault.physical_stock_positions s
            JOIN brickvault.current_project_outputs o ON o.command_id=s.position_id
            JOIN brickvault.project_consumptions u USING(command_id)
            JOIN brickvault.build_project_revisions plan ON plan.command_id=u.completion_id
            WHERE s.origin='project-output' AND s.quantity=1
        ), inputs AS (
            SELECT i.command_id,i.delivery_id,range_agg(i.basis_slots) AS slots,sum(i.quantity) AS units
            FROM stock JOIN brickvault.project_consumption_inputs i ON i.command_id=stock.position_id
            GROUP BY i.command_id,i.delivery_id
        ), selected AS MATERIALIZED (
            SELECT i.command_id,d.id,d.quantity,d.item_cost_extra_digits,b.currency,
                precision.known_item_cost_minor,i.slots,i.units
            FROM inputs i JOIN brickvault.deliveries d ON d.id=i.delivery_id
            JOIN brickvault.purchases b ON b.id=d.purchase_id
            JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
        )
        """ + MaterialLayerCosts + """
        , currencies AS (
            SELECT command_id,currency,sum(known_cost) AS items,
                sum(allocated) FILTER (WHERE charges_complete OR allocated<>0 OR EXISTS (
                    SELECT FROM brickvault.financial_cost_layers l WHERE l.delivery_id=priced.id AND l.slot_amount IS NOT NULL
                )) AS adjustments,
                bool_and(known_cost IS NOT NULL AND NOT untracked) AS items_complete,
                bool_and(charges_complete) AS charges_complete,bool_and(slot_count=units) AS slots_match
            FROM priced GROUP BY command_id,currency
        ), values_by_position AS (
            SELECT command_id,jsonb_agg(jsonb_build_object('currency',currency,'items',items,
                'adjustments',adjustments,'itemsComplete',items_complete,'chargesComplete',charges_complete) ORDER BY currency) AS costs,
                bool_and(slots_match) AS slots_match
            FROM currencies GROUP BY command_id
        )
        SELECT s.position_id,s.project_id,s.name,l.code,s.catalog,v.costs,v.slots_match,s.location_id,s.set_contents,c.id IS NOT NULL,
               s.inspection_version,s.inspection_stock_revision,s.counted_quantity,s.assessment,s.review_required,s.revision,
                   s.disposition_state,s.disposition_revision,s.disposition_id,s.loss_id
        FROM stock s JOIN brickvault.locations l ON l.id=s.location_id
        LEFT JOIN values_by_position v ON v.command_id=s.position_id
        LEFT JOIN brickvault.catalog c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
            AND c.license IN ('operator-owned','permitted')
        ORDER BY l.code,s.name,s.position_id
        """);
        await using var r = await query.ExecuteReaderAsync(token);
        while (await r.ReadAsync(token))
        {
            if (r.IsDBNull(6) || !r.GetBoolean(6))
                throw new InvalidOperationException("Finished stock material slots do not reconcile.");
            var catalog = JsonSerializer.Deserialize<CatalogRow>(r.GetString(4), Wire.Json) ??
                throw new InvalidOperationException("Missing finished stock catalog snapshot.");
            var costs = JsonSerializer.Deserialize<FinishedCurrency[]>(r.GetString(5), Wire.Json) ??
                throw new InvalidOperationException("Missing finished stock valuation.");
            if (costs.Length == 0) throw new InvalidOperationException("Missing finished stock currencies.");
            yield return new(r.GetGuid(0), r.GetGuid(1), r.GetString(2), r.GetString(3), catalog, r.GetGuid(7),
                Optional<short>(r, 8), r.GetBoolean(9), costs, FinishedInspectionStatus.Read(r, 10),
                r.IsDBNull(16) ? null : new(r.GetString(16), r.GetInt32(17), r.GetGuid(18), r.GetGuid(19)));
        }
    }
}
