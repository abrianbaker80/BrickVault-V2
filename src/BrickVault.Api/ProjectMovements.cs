using System.Data;
using System.Text.Json;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectMovement(Guid CommandId, Guid CorrelationId, Guid CheckoutCommandId, Guid ReceiptId,
    DateTime RecordedAt, string Kind, int ProjectRevision, string ProjectName, int Quantity, CatalogRow Catalog,
    Guid HoldId, Guid PositionId, Guid LocationId, string SourceCode, Guid? DestinationId, string? DestinationCode,
    Guid DeliveryId, string PurchaseReference, string DeliveryReference, string Reason);

internal sealed record ProjectMovementPage(Guid ProjectId, int ThroughRevision, DateTime AsOf,
    IReadOnlyList<ProjectMovement> Entries, Guid? NextBefore);

internal sealed partial class BuildProjects
{
    public async Task<ProjectMovementPage> Movements(Guid projectId, int through, Guid? before, CancellationToken token)
    {
        if (projectId == Guid.Empty || through < 1 || before == Guid.Empty) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        await using (var check = Query(connection, tx, """
            SELECT revision FROM brickvault.build_project_revisions WHERE project_id=$1 AND revision=$2
            """, projectId, through))
            if (await check.ExecuteScalarAsync(token) is null) throw Fault.Invalid();

        // Page the immutable events before looking up their original item and receipt.
        // A position with no stock left still has its complete placement lineage.
        var rows = await Rows(connection, tx, """
            WITH events AS MATERIALIZED (
                SELECT x.command_id,x.project_revision,x.release_id,x.transfer_id,NULL::text AS exception_code
                FROM brickvault.project_custody x WHERE x.project_id=$1 AND x.project_revision<=$2
                UNION ALL
                SELECT COALESCE(q.command_id,l.command_id),e.project_revision,e.release_id,NULL,
                       COALESCE(q.location_code,l.location_code)
                FROM brickvault.project_custody_exceptions e
                LEFT JOIN brickvault.stock_quarantines q ON q.id=e.quarantine_id
                LEFT JOIN brickvault.stock_loss_postings l ON l.id=e.loss_id
                WHERE e.project_id=$1 AND e.project_revision<=$2
                UNION ALL
                -- A use command can consume many checkouts. The release gives each
                -- line its own stable cursor, even when timestamps coincide.
                SELECT r.command_id,u.project_revision+1,i.release_id,NULL,i.location_code
                FROM brickvault.project_consumptions u JOIN brickvault.project_consumption_inputs i USING(command_id)
                JOIN brickvault.stock_build_hold_releases r ON r.id=i.release_id
                WHERE u.project_id=$1 AND u.project_revision<$2
            ), page AS (
                SELECT e.*,a.occurred_at FROM events e JOIN brickvault.audit a USING(command_id)
                WHERE $3::uuid IS NULL OR (a.occurred_at,e.command_id)<=(
                    SELECT b.occurred_at,f.command_id FROM events f JOIN brickvault.audit b USING(command_id)
                    WHERE f.command_id=$3)
                ORDER BY a.occurred_at DESC,e.command_id DESC LIMIT 27
            )
            SELECT p.command_id,c.correlation_id,COALESCE(original.command_id,p.command_id),c.entity_id,
                   p.occurred_at,CASE WHEN c.kind='hold-release' AND plan.permanent_use='resale' THEN 'project-output'
                       WHEN c.kind='hold-release' THEN 'project-use' ELSE c.kind END,p.project_revision,plan.name,r.quantity,
                   (SELECT value->'catalog' FROM jsonb_array_elements(plan.lines)
                    WHERE (value#>>'{catalog,id}')::uuid=pos.catalog_id AND (value#>>'{catalog,revision}')::integer=pos.catalog_revision),
                   h.id,h.position_id,h.location_id,COALESCE(t.source_location_code,p.exception_code),
                   t.destination_location_id,t.destination_location_code,d.id,b.reference,d.reference,r.reason
            FROM page p JOIN brickvault.commands c USING(command_id)
            JOIN brickvault.stock_build_hold_releases r ON r.id=p.release_id
            JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
            LEFT JOIN brickvault.project_custody original ON original.replacement_hold_id=h.id
            LEFT JOIN brickvault.placement_transfers t ON t.id=p.transfer_id
            JOIN brickvault.build_project_revisions plan ON plan.project_id=$1 AND plan.revision=p.project_revision
            JOIN brickvault.placement_positions pos ON pos.id=h.position_id
            JOIN brickvault.placements origin ON origin.id=pos.origin_placement_id
            JOIN brickvault.deliveries d ON d.id=origin.delivery_id
            JOIN brickvault.purchases b ON b.id=h.purchase_id
            ORDER BY p.occurred_at DESC,p.command_id DESC
            """, r => new ProjectMovement(r.GetGuid(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3), r.GetDateTime(4),
                r.GetString(5), r.GetInt32(6), r.GetString(7), r.GetInt32(8),
                JsonSerializer.Deserialize<CatalogRow>(r.GetString(9), Wire.Json) ?? throw new InvalidOperationException(),
                r.GetGuid(10), r.GetGuid(11), r.GetGuid(12), r.GetString(13), Optional<Guid>(r, 14),
                r.IsDBNull(15) ? null : r.GetString(15), r.GetGuid(16), r.GetString(17), r.GetString(18), r.GetString(19)),
            token, projectId, through, Nullable(NpgsqlDbType.Uuid, before));
        // Include the cursor row to prove that even an empty final page was
        // reached from this project inside the requested revision bound.
        if (before is not null)
        {
            if (rows.FirstOrDefault()?.CommandId != before) throw Fault.Invalid();
            rows.RemoveAt(0);
        }
        if (rows.Count <= 25) return new(projectId, through, asOf, rows, null);
        rows.RemoveRange(25, rows.Count - 25);
        return new(projectId, through, asOf, rows, rows[^1].CommandId);
    }
}
