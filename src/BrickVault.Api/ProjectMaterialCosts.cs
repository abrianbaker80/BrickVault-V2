using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectMaterialReceipt(Guid DeliveryId, string Currency, int Quantity, int ReviewQuantity,
    string? ItemCostMinor, string AdjustmentMinor, bool AdjustmentsComplete, IReadOnlyList<BuildProjectHold> Holds);
internal sealed record ProjectMaterialCosts(Guid ProjectId, int Revision, DateTime AsOf, IReadOnlyList<ProjectMaterialReceipt> Receipts);

internal sealed partial class BuildProjects
{
    private sealed record LinkedHold((Guid Project, Guid Catalog, int Revision) Key, BuildProjectHold Hold, Guid DeliveryId);

    // Use the same current hold attribution and dispute checks as the feasibility calculation.
    private static Task<List<LinkedHold>> LinkedHolds(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid? projectId, CancellationToken token) =>
        Rows(connection, tx, """
            SELECT link.project_id,p.catalog_id,p.catalog_revision,h.id,h.position_id,l.id,l.code,
                   h.purchase_id,b.reference,d.reference,link.project_revision,h.remaining_quantity,
                   c.revision=p.catalog_revision AND c.integration_eligible
                   AND NOT EXISTS (SELECT FROM brickvault.stock_shortage_cases s WHERE s.position_id=p.id AND s.resolved_by_command_id IS NULL)
                   AND NOT EXISTS (SELECT FROM brickvault.customer_priority_positions q WHERE q.position_id=p.id),p.delivery_id
            FROM brickvault.stock_build_holds link JOIN brickvault.current_build_holds h ON h.id=link.id
            JOIN brickvault.current_placement_stock p ON p.id=h.position_id
            JOIN brickvault.locations l ON l.id=p.location_id JOIN brickvault.catalog c ON c.id=p.catalog_id
            JOIN brickvault.purchases b ON b.id=h.purchase_id JOIN brickvault.deliveries d ON d.id=p.delivery_id
            WHERE link.project_id IS NOT NULL AND h.remaining_quantity>0 AND ($1::uuid IS NULL OR link.project_id=$1)
            ORDER BY l.code,b.reference,d.reference,h.id
            """, r => new LinkedHold((r.GetGuid(0),r.GetGuid(1),r.GetInt32(2)),
                new BuildProjectHold(r.GetGuid(3),r.GetGuid(4),r.GetGuid(5),r.GetString(6),r.GetGuid(7),r.GetString(8),
                    r.GetString(9),r.GetInt32(10),r.GetInt32(11),r.GetBoolean(12)),r.GetGuid(13)), token, Nullable(NpgsqlDbType.Uuid, projectId));

    public async Task<ProjectMaterialCosts> MaterialCosts(Guid id, int revision, CancellationToken token)
    {
        if (id == Guid.Empty || revision < 1) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        await using (var current = Query(connection, tx, """
            SELECT revision FROM brickvault.build_project_revisions WHERE project_id=$1 ORDER BY revision DESC LIMIT 1
            """, id))
        {
            if (await current.ExecuteScalarAsync(token) is not int latest)
                throw new Fault(404, "invalid_reference", "Choose a saved project.");
            if (latest != revision)
                throw new Fault(409, "revision_conflict", "Refresh projects to review the current build before checking costs.");
        }
        var linked = await LinkedHolds(connection, tx, id, token);
        if (linked.Count == 0) return new(id, revision, asOf, []);
        var receipts = linked.ToLookup(row => row.DeliveryId, row => row.Hold);
        var ids = receipts.Select(group => group.Key).ToArray();
        var amounts = ids.Select(key => receipts[key].Where(h => h.Credited).Sum(h => h.RemainingQuantity)).ToArray();

        // Reservations do not own particular cost slots. Model a single consumption now,
        // merging bins of the same delivery before slicing its earliest open slots.
        var rows = await Rows(connection, tx, """
            WITH selected AS MATERIALIZED (
                SELECT d.id,d.quantity,d.item_cost_extra_digits,b.currency,precision.known_item_cost_minor,
                    q.units,brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(d.id),0,q.units) AS slots
                FROM unnest($1::uuid[], $2::integer[]) AS q(id,units)
                JOIN brickvault.deliveries d ON d.id=q.id JOIN brickvault.purchases b ON b.id=d.purchase_id
                JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
            )
            SELECT s.id,s.currency,s.units,
                CASE WHEN s.units>0 THEN brickvault.basis_slot_amount(s.slots,s.quantity,s.known_item_cost_minor,s.item_cost_extra_digits) END,
                COALESCE(layers.known,0)::numeric,
                layers.complete AND NOT EXISTS (
                    SELECT FROM brickvault.financial_invoice_residuals invoice
                    JOIN brickvault.financial_layer_purchases origin ON origin.purchase_id=invoice.purchase_id
                    WHERE origin.delivery_id=s.id AND (invoice.residual_minor IS NULL OR invoice.residual_minor<>0)
                ),
                (SELECT COALESCE(sum(upper(span)-lower(span)),0) FROM unnest(s.slots) span)
            FROM selected s
            CROSS JOIN LATERAL (
                SELECT sum(brickvault.basis_slot_amount(s.slots,l.slot_denominator,l.slot_amount)) AS known,
                    COALESCE(bool_and(l.slot_amount IS NOT NULL),true) AS complete
                FROM brickvault.financial_cost_layers l WHERE l.delivery_id=s.id
            ) layers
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
                    r.GetDecimal(4).ToString("0", CultureInfo.InvariantCulture), r.GetBoolean(5), holds);
            }, token, ids, amounts);
        if (rows.Count != ids.Length) throw new InvalidOperationException("Missing receipt for held materials.");
        await tx.CommitAsync(token);
        return new(id, revision, asOf, rows);
    }
}
