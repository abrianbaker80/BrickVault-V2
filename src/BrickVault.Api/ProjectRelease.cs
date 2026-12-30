using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// The stock loss or quarantine is the replayable parent. The hold release is
// private to that posting and can only commit with its matching disposition.
internal sealed record ProjectRelease([property: JsonRequired] Guid HoldId, [property: JsonRequired] Guid ProjectId,
    [property: JsonRequired] int ProjectRevision, [property: JsonRequired] int Quantity)
{
    internal async Task<Receipt> Release(NpgsqlConnection connection, NpgsqlTransaction tx, Guid purchaseId,
        int expectedRevision, Guid positionId, Guid locationId, string reason, Guid? shortage, Guid? observation, CancellationToken token)
    {
        if (HoldId == Guid.Empty || ProjectId == Guid.Empty || ProjectRevision < 1 || Quantity is < 1 or > 1_000_000)
            throw Fault.Invalid();
        await using (var purchase = Query(connection, tx, """
            SELECT revision FROM brickvault.purchases WHERE id=$1 AND revision=$2 FOR UPDATE
            """, purchaseId, expectedRevision))
            if (await purchase.ExecuteScalarAsync(token) is null) throw Fault.Conflict();
        await using (var project = Query(connection, tx, "SELECT pg_advisory_xact_lock(8503,hashtext($1::text))", ProjectId))
            await project.ExecuteNonQueryAsync(token);
        await using var current = Query(connection, tx, """
            SELECT h.id FROM brickvault.stock_build_holds h JOIN brickvault.project_custody x ON x.replacement_hold_id=h.id
            WHERE h.project_id=$1 AND h.id=$2 AND h.purchase_id=$3 AND h.position_id=$4 AND h.location_id=$5
              AND $6=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=$1)
            """, ProjectId, HoldId, purchaseId, positionId, locationId, ProjectRevision);
        if (await current.ExecuteScalarAsync(token) is null) throw Fault.Conflict();
        var release = new StockHoldReleaseCommand
        {
            HoldId = HoldId, CommandId = Guid.NewGuid(), PurchaseId = purchaseId, ExpectedRevision = expectedRevision,
            Quantity = Quantity, Reason = reason, ShortageId = shortage, ExpectedObservationId = observation
        };
        release.Validate();
        try
        {
            return await BuildHolds.Append(connection, tx, release, release.Digest(), Guid.NewGuid(), token);
        }
        catch (PostgresException ex) when (BuildHolds.Rejection(ex) is { } fault) { throw fault; }
    }

    internal async Task Link(NpgsqlConnection connection, NpgsqlTransaction tx, Receipt released, Receipt posting, CancellationToken token)
    {
        await using var link = Query(connection, tx, """
            INSERT INTO brickvault.project_custody_exceptions(release_id,project_id,project_revision,loss_id,quarantine_id)
            VALUES ($1,$2,$3,$4,$5)
            """, released.EntityId, ProjectId, ProjectRevision,
            Nullable(NpgsqlDbType.Uuid, posting.Kind == "stock-loss" ? posting.EntityId : null),
            Nullable(NpgsqlDbType.Uuid, posting.Kind == "quarantine" ? posting.EntityId : null));
        await link.ExecuteNonQueryAsync(token);
    }
}
