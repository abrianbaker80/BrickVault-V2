using System.Data;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Pricing
{
    private const string LineFields = """
        l.binding_id,l.snapshot,COALESCE(p.state,o.disposition,'preview'),COALESCE(p.reason,o.reason),
        o.intent_id,p.revision,p.attempt_id,p.observed,p.updated_at
        """;
    private const string LineTables = """
        FROM brickvault.pricing_batch_lines l
        LEFT JOIN brickvault.pricing_line_outcomes o USING(batch_id,binding_id)
        LEFT JOIN brickvault.sim_publication_intents p ON p.id=o.intent_id
        """;
    private sealed record StoredLine(Guid BindingId, PricingLot Snapshot, string Fingerprint);

    internal async Task<PricingBatch> Preview(PricingPreviewCommand command, CancellationToken token)
    {
        if (command.BindingIds is not { Length: > 0 and <= MaxSelection } ||
            command.BindingIds.Any(id => id == Guid.Empty) || command.BindingIds.Distinct().Count() != command.BindingIds.Length)
            throw Invalid();
        command = command with { BindingIds = command.BindingIds.Order().ToArray() };
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Publication.LockLocal(connection, tx, token);
        if (!await Replay(connection, tx, command.CommandId, "preview", command, token))
        {
            await LockBindings(connection, tx, token);
            var bindings = new List<Binding>();
            foreach (var id in command.BindingIds) bindings.Add(await Lookup(connection, tx, id, token));
            await LockOffers(connection, tx, bindings.Select(binding => binding.OfferId), token);
            var now = DateTime.UtcNow;
            var selected = new List<StoredLine>();
            foreach (var binding in bindings)
            {
                var decision = await Current(connection, tx, binding, now, token);
                selected.Add(new(binding.Id, decision.Row, decision.Fingerprint));
            }
            await Register(connection, tx, command.CommandId, "preview", command, token);
            await Exec(connection, tx, """
                INSERT INTO brickvault.pricing_batches(id,token) VALUES($1,$2)
                """, token, command.CommandId, SelectionToken(command.CommandId, selected));
            foreach (var line in selected)
                await Exec(connection, tx, """
                    INSERT INTO brickvault.pricing_batch_lines(batch_id,binding_id,snapshot,fingerprint) VALUES($1,$2,$3,$4)
                    """, token, command.CommandId, line.BindingId, Json(line.Snapshot), line.Fingerprint);
        }
        var result = await Batch(connection, tx, command.CommandId, token);
        await tx.CommitAsync(token);
        return result;
    }

    internal async Task<PricingBatch> Send(Guid batchId, PricingSendCommand command, CancellationToken token)
    {
        if (command.Token is not { Length: 64 } || !PublicationRules.ValidReason(command.Reason)) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Publication.LockLocal(connection, tx, token);
        if (!await Replay(connection, tx, command.CommandId, "send", new { batchId, command }, token))
        {
            var batch = await Batch(connection, tx, batchId, token);
            if (batch.SendCommandId.HasValue)
                throw new Fault(409, "pricing_batch_sent", "This exact selection already has a send receipt. Open the batch to review its lines.");
            var selected = await Rows(connection, tx, """
                SELECT binding_id,snapshot,fingerprint FROM brickvault.pricing_batch_lines WHERE batch_id=$1 ORDER BY binding_id
                """, row => new StoredLine(row.GetGuid(0), Read<PricingLot>(row, 1)!, row.GetString(2)), token, batchId);
            if (batch.Token != command.Token || command.Token != SelectionToken(batchId, selected))
                throw new Fault(409, "pricing_selection_changed", "Create a fresh exact selection preview before sending pricing changes.");
            await LockBindings(connection, tx, token);
            await LockOffers(connection, tx, selected.Select(line => line.Snapshot.Lot.OfferId), token);
            await Register(connection, tx, command.CommandId, "send", new { batchId, command }, token);
            await Exec(connection, tx, """
                INSERT INTO brickvault.pricing_batch_sends(id,batch_id,reason) VALUES($1,$2,$3)
                """, token, command.CommandId, batchId, command.Reason);
            var now = DateTime.UtcNow;
            foreach (var line in selected)
                await AuthorizeLine(connection, tx, batchId, line, command.Reason, now, token);
        }
        var result = await Batch(connection, tx, batchId, token);
        await tx.CommitAsync(token);
        return result;
    }

    private static async Task AuthorizeLine(NpgsqlConnection connection, NpgsqlTransaction tx, Guid batchId, StoredLine line,
        string note, DateTime now, CancellationToken token)
    {
        var binding = await Lookup(connection, tx, line.BindingId, token);
        var current = await Current(connection, tx, binding, now, token);
        var reason = current.Row.Control?.Locked == true || line.Snapshot.Control?.Locked == true ? "price_locked" :
            current.Fingerprint != line.Fingerprint ? "pricing_snapshot_changed" :
            current.Row.Reasons.FirstOrDefault();
        Guid? intent = null;
        if (reason is null && current.Row.Recommendation is { } recommendation)
        {
            var command = new PublicationIntentCommand
            {
                CommandId = Guid.NewGuid(),
                OfferId = binding.OfferId,
                Token = current.PublicationToken,
                Operation = "terms",
                Terms = new(null, null, recommendation.Price.Minor, null, null, null, null),
                Reason = note
            };
            try
            {
                await Publication.QueuePricing(connection, tx, command, current.Basis, token);
                intent = command.CommandId;
            }
            catch (Fault error) when (error.Code == "publication_precondition") { reason = "publication_precondition"; }
        }
        await Exec(connection, tx, """
            INSERT INTO brickvault.pricing_line_outcomes(batch_id,binding_id,disposition,reason,intent_id)
            VALUES($1,$2,$3,$4,$5)
            """, token, batchId, line.BindingId, intent.HasValue ? "authorized" : "blocked",
            intent.HasValue ? "operator_authorized" : reason ?? "recommendation_unavailable", Nullable(NpgsqlDbType.Uuid, intent));
    }

    internal async Task<PricingBatch> Batch(Guid batchId, CancellationToken token)
    {
        if (batchId == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        return await Batch(connection, tx, batchId, token);
    }

    private static async Task<PricingBatch> Batch(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token)
    {
        var info = (await Rows(connection, tx, """
            SELECT b.token,c.recorded_at,s.id,q.recorded_at,s.reason
            FROM brickvault.pricing_batches b JOIN brickvault.pricing_commands c ON c.id=b.id
            LEFT JOIN brickvault.pricing_batch_sends s ON s.batch_id=b.id
            LEFT JOIN brickvault.pricing_commands q ON q.id=s.id WHERE b.id=$1
            """, row => (Token: row.GetString(0), Created: row.GetDateTime(1), SentId: Optional<Guid>(row, 2),
                Sent: Optional<DateTime>(row, 3), Reason: Text(row, 4)), token, id)).SingleOrDefault();
        if (info.Token is null) throw new Fault(404, "unknown_pricing_batch", "The selected pricing batch was not found.");
        var lines = await Rows(connection, tx, $"SELECT {LineFields} {LineTables} WHERE l.batch_id=$1 ORDER BY l.binding_id",
            ReadLine, token, id);
        return new(id, info.Token, info.Created, info.SentId, info.Sent, info.Reason, lines);
    }

    private static Task<List<PricingBatchSummary>> RecentBatches(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token) =>
        Rows(connection, tx, """
            WITH recent AS (
                SELECT b.id,c.recorded_at
                FROM brickvault.pricing_batches b JOIN brickvault.pricing_commands c ON c.id=b.id
                ORDER BY c.recorded_at DESC,b.id LIMIT 25
            )
            SELECT r.id,r.recorded_at,count(*)::integer,q.recorded_at,count(o.intent_id)::integer,
                count(*) FILTER (WHERE p.state='confirmed')::integer
            FROM recent r JOIN brickvault.pricing_batch_lines l ON l.batch_id=r.id
            LEFT JOIN brickvault.pricing_batch_sends s ON s.batch_id=r.id
            LEFT JOIN brickvault.pricing_commands q ON q.id=s.id
            LEFT JOIN brickvault.pricing_line_outcomes o ON o.batch_id=l.batch_id AND o.binding_id=l.binding_id
            LEFT JOIN brickvault.sim_publication_intents p ON p.id=o.intent_id
            GROUP BY r.id,r.recorded_at,q.recorded_at ORDER BY r.recorded_at DESC,r.id
            """, row => new PricingBatchSummary(row.GetGuid(0), row.GetDateTime(1), row.GetInt32(2),
                Optional<DateTime>(row, 3), row.GetInt32(4), row.GetInt32(5)), token);

    private static PricingLine ReadLine(NpgsqlDataReader row)
    {
        var snapshot = Read<PricingLot>(row, 1)!;
        var state = row.GetString(2);
        var intent = Optional<Guid>(row, 4);
        var revision = Optional<int>(row, 5);
        var attempt = Optional<Guid>(row, 6);
        var observed = Read<PublicationListing>(row, 7);
        var confirmation = state == "confirmed" && observed is { } && intent is Guid request && attempt is Guid wire &&
            revision is int version && snapshot.Recommendation?.Price is { } proposed &&
            observed.InventoryId == snapshot.Lot.InventoryId && observed.Terms.UnitPriceMinor == proposed.Minor
            ? new PricingConfirmation(proposed, request, wire, version, row.GetDateTime(8)) : null;
        return new(row.GetGuid(0), snapshot, state, Text(row, 3), intent, revision, attempt, confirmation);
    }

    private static string SelectionToken(Guid id, IEnumerable<StoredLine> selected) =>
        PublicationRules.Digest(new { Publication.RestoreGeneration, id, Lines = selected.OrderBy(line => line.BindingId)
            .Select(line => new { line.BindingId, line.Fingerprint }) });

    private static async Task LockOffers(NpgsqlConnection connection, NpgsqlTransaction tx, IEnumerable<Guid> offers, CancellationToken token)
    {
        foreach (var offer in offers.Distinct().Order())
            await LotOwnership.LockPublicationOffer(connection, tx, offer, token);
    }

    internal static async Task<string?> PriceDispatchProblem(NpgsqlConnection connection, NpgsqlTransaction tx, Guid? bindingId,
        Guid? intent, CancellationToken token)
    {
        if (bindingId is not Guid binding) return null;
        var control = await CurrentControl(connection, tx, binding, token);
        if (control?.Locked == true) return "price_locked";
        if (intent is not Guid id) return null;
        var snapshot = (await Rows(connection, tx, """
            SELECT l.snapshot FROM brickvault.pricing_line_outcomes o JOIN brickvault.pricing_batch_lines l USING(batch_id,binding_id)
            WHERE o.intent_id=$1
            """, row => Read<PricingLot>(row, 0)!, token, id)).SingleOrDefault();
        if (snapshot?.Recommendation is not { } proposed) return null;
        if (snapshot.Control?.Id != control?.Id) return "pricing_override_changed";
        if (proposed.Source == "manual-override") return null;
        var rule = await CurrentRule(connection, tx, proposed.Price.Currency, token);
        if (rule is null || rule.Id != proposed.DecisionId) return "pricing_rule_changed";
        if (proposed.ValidUntil <= DateTime.UtcNow) return "guide_expired";
        var guide = await CurrentGuide(connection, tx, binding, GuideScope(snapshot.Lot, rule.GuideType), token);
        return guide.Known?.Id != proposed.GuideAttemptId ? "pricing_guide_changed" : null;
    }
}
