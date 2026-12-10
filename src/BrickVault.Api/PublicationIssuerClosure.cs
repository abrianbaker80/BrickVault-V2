using System.Data;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record PublicationIssuerClosureCommand(Guid ReconciliationId, string Reason, Guid? IntentId,
    PublicationIntentCommand? OriginalIntent, PublicationResolutionCommand? OriginalResolution);

internal sealed record PublicationIssuerClosure(Guid CommandId, Guid ReconciliationId, DateTime RecordedAt, string Reason,
    Guid? IntentId, PublicationIntentCommand? OriginalIntent, PublicationResolutionCommand? OriginalResolution,
    string ExternalOutcome);

internal sealed record PublicationIssuerEvidence(Guid Id, DateTime FinishedAt);
internal sealed record PublicationIssuerClosurePage(PublicationIssuerClosure? Closure, PublicationIssuerEvidence? Evidence);
internal sealed record PublicationIssuerClosureSummary(Guid CommandId, DateTime RecordedAt, string Reason);
internal sealed record PublicationIssuerClosureIndex(IReadOnlyList<PublicationIssuerClosureSummary> Closures);

internal sealed partial class Publication
{
    internal async Task<PublicationIssuerClosureIndex> RecentIssuerClosures(Session session, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        var recent = await Rows(connection, tx, """
            SELECT command_id,recorded_at,reason FROM brickvault.sim_publication_issuer_closures
            WHERE workspace_id=$1 ORDER BY recorded_at DESC,command_id LIMIT 20
            """, row => new PublicationIssuerClosureSummary(row.GetGuid(0), row.GetDateTime(1), row.GetString(2)),
            token, session.WorkspaceId);
        return new(recent);
    }

    internal async Task<PublicationIssuerClosurePage> IssuerClosure(Guid id, Session session, CancellationToken token)
    {
        if (id == Guid.Empty) throw InvalidIssuerClosure();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var existing = await ClosedIssuer(connection, tx, id, session.WorkspaceId, token);
        return new(existing.Closure, existing.Closure is null ? await CurrentIssuerEvidence(connection, tx, token) : null);
    }

    internal async Task<PublicationIssuerClosure> CloseIssuer(Guid id, Session session, PublicationIssuerClosureCommand command,
        CancellationToken token)
    {
        if (id == Guid.Empty || command.ReconciliationId == Guid.Empty || !PublicationRules.ValidReason(command.Reason) ||
            !ValidIssuerOriginal(id, command)) throw InvalidIssuerClosure();

        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var hash = PublicationRules.Digest(command);
        var previous = await ClosedIssuer(connection, tx, id, session.WorkspaceId, token);
        if (previous.Closure is { } closed)
        {
            if (previous.Hash != hash) throw new Fault(409, "publication_issuer_closure_conflict",
                "This original command already has a closure receipt. Review its recorded reason and evidence.");
            return closed;
        }
        await using var recorded = Query(connection, tx, """
            SELECT EXISTS(SELECT FROM brickvault.sim_publication_events WHERE command_id=$1)
                OR EXISTS(SELECT FROM brickvault.sim_publication_intents WHERE id=$1)
            """, id);
        if (await recorded.ExecuteScalarAsync(token) is true)
            throw new Fault(409, "publication_issuer_has_receipt", "The original command has a publication receipt. Open that receipt for review.");

        var generation = Identity(RestoreGeneration);
        var store = Identity(Environment.GetEnvironmentVariable("BV_PUBLICATION_STORE_ID"));
        if (generation is null || store is null ||
            (await InventoryReconciliation.IssuerEvidence(connection, tx, generation.Value, store.Value, token))?.Id != command.ReconciliationId)
            throw new Fault(409, "publication_issuer_evidence_unqualified",
                "Review a fresh complete inventory reconciliation from the commissioned simulator in this restored workspace.");

        await RequireObsoleteAuthority(connection, tx, command, token);
        await Exec(connection, tx, """
            INSERT INTO brickvault.sim_publication_issuer_closures(command_id,workspace_id,actor,original_intent,original_resolution,
                intent_id,reconciliation_id,restore_generation,store_id,reason,request_hash)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            """, token, id, session.WorkspaceId, session.Actor, Json(command.OriginalIntent), Json(command.OriginalResolution),
            Nullable(NpgsqlDbType.Uuid, command.IntentId), command.ReconciliationId, generation.Value, store.Value, command.Reason, hash);
        var result = (await ClosedIssuer(connection, tx, id, session.WorkspaceId, token)).Closure!;
        await tx.CommitAsync(token);
        return result;
    }

    private static bool ValidIssuerOriginal(Guid id, PublicationIssuerClosureCommand command) =>
        (command.OriginalIntent is { } create && command.OriginalResolution is null && command.IntentId is null &&
         create.CommandId == id && create.OfferId != Guid.Empty && PublicationRules.ValidReason(create.Reason) &&
         create.Operation is "create" or "quantity" or "terms" or "withdraw" or "retain" or "delete" &&
         PublicationRules.ValidTerms(create.Terms)) ||
        (command.OriginalResolution is { } review && command.OriginalIntent is null && command.IntentId is Guid intentId &&
         intentId != Guid.Empty && review.CommandId == id && PublicationRules.ValidReason(review.Reason) &&
         review.Resolution is "acknowledge" or "cancel" or "refresh" or "inspect-settlement" or "close-settlement");

    private static async Task RequireObsoleteAuthority(NpgsqlConnection connection, NpgsqlTransaction tx,
        PublicationIssuerClosureCommand command, CancellationToken token)
    {
        string? current = null;
        string original;
        if (command.OriginalIntent is { } intent)
        {
            original = intent.Token;
            if (await LotOwnership.ForPublication(connection, tx, intent.OfferId, token) is not null)
                current = await AuthorizationToken(connection, tx, await Basis(connection, tx, intent.OfferId, token), token);
        }
        else
        {
            original = command.OriginalResolution!.ReviewToken;
            var target = (await Load(connection, tx, "WHERE id=$1", token, command.IntentId!.Value)).SingleOrDefault();
            if (target is not null) current = await ReviewToken(connection, tx, target, token);
        }
        if (current is not null && current == original)
            throw new Fault(409, "publication_issuer_authority_current", "The original authorization is still current. Review its normal same-command options.");
    }

    private static async Task<PublicationIssuerEvidence?> CurrentIssuerEvidence(NpgsqlConnection connection,
        NpgsqlTransaction tx, CancellationToken token)
    {
        var generation = Identity(RestoreGeneration);
        var store = Identity(Environment.GetEnvironmentVariable("BV_PUBLICATION_STORE_ID"));
        if (generation is not Guid active || store is not Guid commissioned) return null;
        var evidence = await InventoryReconciliation.IssuerEvidence(connection, tx, active, commissioned, token);
        return evidence is { } verified ? new(verified.Id, verified.FinishedAt) : null;
    }

    private static Guid? Identity(string? raw) => Guid.TryParseExact(raw, "D", out var id) && id != Guid.Empty ? id : null;

    private static async Task<(PublicationIssuerClosure? Closure, string? Hash)> ClosedIssuer(NpgsqlConnection connection,
        NpgsqlTransaction tx, Guid id, Guid workspace, CancellationToken token) =>
        (await Rows(connection, tx, """
            SELECT reconciliation_id,recorded_at,reason,intent_id,original_intent,original_resolution,request_hash
            FROM brickvault.sim_publication_issuer_closures WHERE command_id=$1 AND workspace_id=$2
            """, row => ((PublicationIssuerClosure?)new PublicationIssuerClosure(id, row.GetGuid(0), row.GetDateTime(1), row.GetString(2),
                Optional<Guid>(row, 3), Read<PublicationIntentCommand>(row, 4), Read<PublicationResolutionCommand>(row, 5), "unknown"),
                (string?)row.GetString(6)), token, id, workspace)).SingleOrDefault();

    private static async Task RequireOpenIssuer(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token)
    {
        await using var check = Query(connection, tx, "SELECT EXISTS(SELECT FROM brickvault.sim_publication_issuer_closures WHERE command_id=$1)", id);
        if (await check.ExecuteScalarAsync(token) is true)
            throw new Fault(409, "publication_issuer_closed", "This original command was closed without attributing a store change.");
    }

    private static Fault InvalidIssuerClosure() => new(400, "invalid_publication_issuer_closure",
        "Supply the original command, qualifying reconciliation and scoped operator reason.");
}
