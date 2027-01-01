using System.Data;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedDraftEstimate(Guid PositionId, Guid ProjectId, Guid OfferId, int DraftVersion,
    int StockRevision, int InspectionVersion, bool OpeningMaterials, ProjectResaleAllocation Allocation);

internal sealed partial class BuildProjects
{
    public async Task<FinishedDraftEstimate> DraftEstimate(Guid positionId, Guid offerId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);

        // Read the operator's price, custody and all invoice adjustments at one instant.
        // No amount or cost supplied by a caller can replace the recorded evidence.
        var draft = await FinishedDrafts.Active(connection, tx, positionId, offerId, token);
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
