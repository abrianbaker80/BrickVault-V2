using System.Data;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedDraftEstimate(Guid PositionId, Guid ProjectId, Guid OfferId, int DraftVersion,
    int StockRevision, int InspectionVersion, bool OpeningMaterials, ProjectResaleAllocation Allocation);

internal sealed partial class BuildProjects
{
    public async Task<FinishedDraftEstimate> DraftEstimate(Guid positionId, Guid offerId, CancellationToken token)
    {
        if (positionId == Guid.Empty || offerId == Guid.Empty) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);

        // Read the operator's price, custody and all invoice adjustments at one instant.
        // No amount or cost supplied by a caller can replace the recorded evidence.
        var rows = await Rows(connection, tx, """
            SELECT u.project_id,d.version,o.revision,o.inspection_version,d.currency,d.unit_price_minor
            FROM brickvault.current_finished_drafts d
            JOIN brickvault.current_project_outputs o ON o.command_id=d.position_id
            JOIN brickvault.project_consumptions u ON u.command_id=o.command_id
            JOIN brickvault.catalog c ON c.id=o.catalog_id AND c.revision=o.catalog_revision
            WHERE d.position_id=$1 AND d.offer_id=$2 AND d.active AND NOT o.review_required
              AND (o.disposition_state IS NULL OR o.disposition_state='available')
              AND c.integration_eligible AND NOT EXISTS (
                  SELECT FROM brickvault.location_registry_events e WHERE e.location_id=o.location_id AND e.kind='archived')
            """, r => (Project: r.GetGuid(0), Version: r.GetInt32(1), Stock: r.GetInt32(2), Inspection: r.GetInt32(3),
                Currency: r.GetString(4), Price: r.GetInt32(5)), token, positionId, offerId);
        if (rows.Count == 0)
            throw new Fault(409, "finished_draft_conflict", "Review the current draft, bin, catalog and inspection before estimating shares.");

        var draft = rows.Single();
        var posted = await ReadUseEvidence(connection, tx, draft.Project, positionId, token, includeSources: false);
        var opening = posted.OpeningMaterials is { Count: > 0 };
        // A declared opening basis is a cost without an original purchase.
        // Allocating only the known fraction would overstate receipt owners' shares.
        var split = opening
            ? new ProjectResaleAllocation(draft.Currency, draft.Price, draft.Price, "unverified-source", [])
            : BuildRevenue.SplitCosts(draft.Price, draft.Currency, posted.Materials,
                await PostedContributions(connection, tx, positionId, token));
        return new(positionId, draft.Project, offerId, draft.Version, draft.Stock, draft.Inspection, opening, split);
    }
}
