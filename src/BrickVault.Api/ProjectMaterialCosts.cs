using System.Data;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectMaterialReceipt(Guid DeliveryId, string Currency, int Quantity, int ReviewQuantity,
    string? ItemCostMinor, string AdjustmentMinor, bool AdjustmentsComplete, IReadOnlyList<BuildProjectHold> Holds,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] bool UntrackedMaterials = false) : IMaterialCost;
internal sealed record ProjectOpeningMaterial(Guid HoldId, int Revision, int Quantity, bool Credited,
    string Currency, string ItemCostMinor);
internal sealed record ProjectMaterialCosts(Guid ProjectId, int Revision, DateTime AsOf, IReadOnlyList<ProjectMaterialReceipt> Receipts,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectResaleAllocation? Resale = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<ProjectOpeningMaterial>? OpeningMaterials = null);

internal sealed partial class BuildProjects
{
    private const string SelectedMaterials = """
            WITH RECURSIVE selected AS MATERIALIZED (
                SELECT d.id,d.quantity,d.item_cost_extra_digits,b.currency,precision.known_item_cost_minor,
                    q.units,brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(d.id),0,q.units) AS slots
                FROM unnest($1::uuid[], $2::integer[]) AS q(id,units)
                JOIN brickvault.deliveries d ON d.id=q.id JOIN brickvault.purchases b ON b.id=d.purchase_id
                JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
            )
            """;

    // Compute both quotes and posted costs on their supplied slots. A later invoice
    // changes the attributed charges, never the units or the original receipt amount.
    private const string MaterialLayerCosts = """
            , ancestry(root,id) AS (
                SELECT id,id FROM selected WHERE units>0
                UNION
                SELECT a.root,t.source_delivery_id FROM ancestry a
                JOIN brickvault.financial_transform_weights t ON t.child_delivery_id=a.id
            )
            , priced AS (
            SELECT s.*,
                CASE WHEN s.units>0 THEN brickvault.basis_slot_amount(s.slots,s.quantity,s.known_item_cost_minor,s.item_cost_extra_digits) END AS known_cost,
                COALESCE(layers.known,0)::numeric AS allocated,
                layers.complete AND NOT EXISTS (
                    SELECT FROM brickvault.financial_invoice_residuals invoice
                    JOIN brickvault.financial_layer_purchases origin ON origin.purchase_id=invoice.purchase_id
                    WHERE origin.delivery_id=s.id AND (invoice.residual_minor IS NULL OR invoice.residual_minor<>0)
                ) AS charges_complete,
                (SELECT COALESCE(sum(upper(span)-lower(span)),0) FROM unnest(s.slots) span) AS slot_count,
                EXISTS (
                    SELECT FROM ancestry a JOIN brickvault.figure_repairs repair ON repair.output_delivery_id=a.id
                    CROSS JOIN LATERAL jsonb_array_elements(repair.replacements) AS parts(line)
                    WHERE a.root=s.id AND (line->>'untracked')::integer>0
                ) AS untracked
            FROM selected s
            CROSS JOIN LATERAL (
                SELECT sum(brickvault.basis_slot_amount(s.slots,l.slot_denominator,l.slot_amount)) AS known,
                    COALESCE(bool_and(l.slot_amount IS NOT NULL),true) AS complete
                FROM brickvault.financial_cost_layers l WHERE l.delivery_id=s.id
            ) layers
            )
            """;

    internal static async Task<(decimal AdjustmentMinor, bool Complete)> SelectedInvoiceAdjustments(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid deliveryId, int quantity, CancellationToken token)
    {
        var rows = await Rows(connection, tx, SelectedMaterials + MaterialLayerCosts + "\n" + """
            SELECT allocated,charges_complete AND NOT untracked,slot_count FROM priced
            """, r => (AdjustmentMinor: r.GetDecimal(0), Complete: r.GetBoolean(1), Slots: r.GetInt64(2)),
            token, new[] { deliveryId }, new[] { quantity });
        if (rows.Count != 1 || rows[0].Slots != quantity)
            throw new InvalidOperationException("Incomplete selected material cost slots.");
        return (rows[0].AdjustmentMinor, rows[0].Complete);
    }

    private sealed record LinkedHold((Guid Project, Guid Catalog, int Revision) Key, BuildProjectHold Hold, Guid DeliveryId);

    // Use the same current hold attribution and dispute checks as the feasibility calculation.
    private static Task<List<LinkedHold>> LinkedHolds(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid? projectId, CancellationToken token) =>
        Rows(connection, tx, """
            SELECT link.project_id,p.catalog_id,p.catalog_revision,h.id,h.position_id,l.id,l.code,
                   h.purchase_id,b.reference,d.reference,link.project_revision,h.remaining_quantity,
                   c.revision=p.catalog_revision AND c.integration_eligible
                   AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases s WHERE s.position_id=p.id AND s.resolved_by_command_id IS NULL)
                   AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions q WHERE q.position_id=p.id),p.delivery_id,
                   b.revision,EXISTS (SELECT FROM brickvault.project_custody x WHERE x.replacement_hold_id=h.id),
                   (SELECT s.id FROM brickvault.stock_shortage_cases s WHERE s.position_id=p.id AND s.resolved_by_command_id IS NULL)
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.current_placement_stock p ON p.id=h.position_id
            JOIN brickvault.locations l ON l.id=p.location_id JOIN brickvault.catalog c ON c.id=p.catalog_id
            JOIN brickvault.purchases b ON b.id=h.purchase_id JOIN brickvault.deliveries d ON d.id=p.delivery_id
            WHERE link.project_id IS NOT NULL AND h.remaining_quantity>0 AND ($1::uuid IS NULL OR link.project_id=$1)
            ORDER BY l.code,b.reference,d.reference,h.id
            """, r => new LinkedHold((r.GetGuid(0),r.GetGuid(1),r.GetInt32(2)),
                new BuildProjectHold(r.GetGuid(3),r.GetGuid(4),r.GetGuid(5),r.GetString(6),r.GetGuid(7),r.GetString(8),
                    r.GetString(9),r.GetInt32(10),r.GetInt32(11),r.GetBoolean(12),r.GetInt32(14),r.GetBoolean(15),Optional<Guid>(r,16)),r.GetGuid(13)), token, Nullable(NpgsqlDbType.Uuid, projectId));

    // The opening declaration values pieces but supplies no purchase to
    // receive resale proceeds. Keep that basis distinct from receipt costs.
    private static async Task<IReadOnlyList<ProjectOpeningMaterial>?> OpeningMaterials(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid projectId, CancellationToken token)
    {
        var holds = await Rows(connection, tx, """
            SELECT hold_id,revision,remaining_quantity,credited,run_id,position_id,location_id,listing
            FROM brickvault.current_project_opening_reservations WHERE project_id=$1 ORDER BY hold_id
            """, r => (Id: r.GetGuid(0), Revision: r.GetInt32(1), Quantity: r.GetInt32(2), Credited: r.GetBoolean(3),
                Run: r.GetGuid(4), Position: r.GetGuid(5), Location: r.GetGuid(6), Listing: r.GetString(7)), token, projectId);
        if (holds.Count == 0) return null;
        var requested = holds.Select(h => h.Position).ToHashSet();
        Dictionary<Guid, FinancialOpeningPosition> stock = [];
        await foreach (var item in OpeningValuation.Read(connection, tx, token,
            positionId: requested.Count == 1 ? requested.Single() : null))
        {
            var position = item.Position;
            if (requested.Contains(position.PositionId) && !stock.TryAdd(position.PositionId, position))
                throw OpeningValuation.Incomplete();
        }
        return holds.Select(h =>
        {
            if (!stock.TryGetValue(h.Position, out var p) || p.RunId != h.Run || p.LocationId != h.Location ||
                p.InventoryId != h.Listing || p.BuildQuantity < h.Quantity || p.Currency != "USD")
                throw OpeningValuation.Incomplete();
            var minor = p.UnitCost * h.Quantity * 100m;
            return new ProjectOpeningMaterial(h.Id, h.Revision, h.Quantity, h.Credited, p.Currency,
                minor.ToString("0.#", CultureInfo.InvariantCulture));
        }).ToArray();
    }

    public async Task<ProjectMaterialCosts> MaterialCosts(Guid id, int revision, CancellationToken token,
        int? saleMinor = null, string? saleCurrency = null)
    {
        if (id == Guid.Empty || revision < 1 || saleMinor.HasValue != (saleCurrency is not null) ||
            saleMinor is < 1 or > 100_000_000 || saleCurrency is not null &&
            (saleCurrency.Length != 3 || saleCurrency.Any(c => c is < 'A' or > 'Z'))) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        SavedLine[] requirements = [];
        await using (var current = Query(connection, tx, """
            SELECT revision,NOT archived AND permanent_use='resale' AND build_status<>'completed',
                CASE WHEN $2 THEN lines END
            FROM brickvault.build_project_revisions WHERE project_id=$1 ORDER BY revision DESC LIMIT 1
            """, id, saleMinor.HasValue))
        await using (var reader = await current.ExecuteReaderAsync(token))
        {
            if (!await reader.ReadAsync(token))
                throw new Fault(404, "invalid_reference", "Choose a saved project.");
            if (reader.GetInt32(0) != revision)
                throw new Fault(409, "revision_conflict", "Refresh projects to review the current build before checking costs.");
            if (saleMinor.HasValue)
            {
                if (reader.IsDBNull(1) || !reader.GetBoolean(1))
                    throw new Fault(409, "revision_conflict", "Choose an open resale build to estimate purchase shares.");
                requirements = JsonSerializer.Deserialize<SavedLine[]>(reader.GetString(2), Wire.Json) ?? throw new InvalidOperationException();
            }
        }
        var opening = await OpeningMaterials(connection, tx, id, token);
        var linked = await LinkedHolds(connection, tx, id, token);
        if (linked.Count == 0)
            return new(id, revision, asOf, [], saleMinor is { } sale ? BuildRevenue.Split(sale, saleCurrency!, [], [], false) : null, opening);
        var receipts = linked.ToLookup(row => row.DeliveryId, row => row.Hold);
        var ids = receipts.Select(group => group.Key).ToArray();
        var amounts = ids.Select(key => receipts[key].Where(h => h.Credited).Sum(h => h.RemainingQuantity)).ToArray();

        // Reservations do not own particular cost slots. Model a single consumption now,
        // merging bins of the same delivery before slicing its earliest open slots.
        var rows = await Rows(connection, tx, SelectedMaterials + MaterialLayerCosts + "\n" + """
            SELECT id,currency,units,known_cost,allocated,charges_complete,slot_count,untracked FROM priced s
            ORDER BY s.currency,s.id
            """, r =>
            {
                var delivery = r.GetGuid(0);
                int units = r.GetInt32(2);
                if (r.GetInt64(6) != units) throw new InvalidOperationException("Incomplete material cost slots.");
                var holds = receipts[delivery].ToArray();
                return new ProjectMaterialReceipt(delivery, r.GetString(1), units,
                    holds.Where(h => !h.Credited).Sum(h => h.RemainingQuantity),
                    Optional<decimal>(r, 3)?.ToString("0.###", CultureInfo.InvariantCulture),
                    r.GetDecimal(4).ToString("0", CultureInfo.InvariantCulture), r.GetBoolean(5), holds, r.GetBoolean(7));
            }, token, ids, amounts);
        if (rows.Count != ids.Length) throw new InvalidOperationException("Missing receipt for held materials.");
        ProjectResaleAllocation? resale = null;
        if (saleMinor is { } price)
        {
            var held = linked.ToLookup(row => (row.Key.Catalog, row.Key.Revision));
            bool fullyHeld = opening is null && held.Count == requirements.Length && requirements.All(line =>
                held[(line.Catalog.Id, line.Catalog.Revision)].Sum(row => row.Hold.RemainingQuantity) == line.Quantity);
            var origins = await MaterialSources(connection, tx, ids, amounts, token);
            resale = BuildRevenue.Split(price, saleCurrency!, rows, origins, fullyHeld);
        }
        await tx.CommitAsync(token);
        return new(id, revision, asOf, rows, resale, opening);
    }
}
