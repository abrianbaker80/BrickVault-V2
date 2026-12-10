using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal enum MarketplaceCallKind { Order, Confirmation, Background }

internal sealed record MarketplaceHttpResult(bool Sent, int? StatusCode, byte[]? Bytes, string? Failure, DateTime? NextEligibleAt = null)
{
    internal TimeSpan? RetryAfter { get; init; }
    internal bool ResponseEnded { get; init; }
}

internal sealed record MarketplaceUsage(string Source, DateTime AsOf, int DailyLimit, int OrderReserve, int DailyUsed,
    int RollingUsed, int OrderRemaining, int OtherRemaining, DateTime? CooldownUntil, bool RecoveryReadRequired, bool PolicyConfirmationRequired, DateTime? NextOrderEligibleAt,
    DateTime? NextOtherEligibleAt, int AwaitingContents, DateTime? OldestAwaitingAt, int OpenReview, DateTime? LastCompleteAt);

internal sealed class MarketplaceAdmission(NpgsqlDataSource db)
{
    private const int DefaultLimit = 2400;
    private const int DefaultReserve = 480;
    private const int Lock = 70;

    private static DateTime? RecoveryBoundary(string name)
    {
        var setting = Environment.GetEnvironmentVariable(name);
        if (setting is null) return null;
        if (!DateTimeOffset.TryParseExact(setting, "yyyy-MM-dd'T'HH:mm:ss.FFFFFFFzzz",
                CultureInfo.InvariantCulture, DateTimeStyles.None, out var time) || time.Offset != TimeSpan.Zero)
            throw new StartupFault("invalid_marketplace_recovery_boundary");
        return time.UtcDateTime;
    }

    private static Guid? PolicyGeneration()
    {
        var setting = Environment.GetEnvironmentVariable("BV_MARKETPLACE_POLICY_GENERATION");
        if (setting is null) return null;
        if (!Guid.TryParseExact(setting, "D", out var generation) || generation == Guid.Empty)
            throw new StartupFault("invalid_marketplace_policy_generation");
        return generation;
    }

    internal static bool Deferred(string? reason) => reason is "admission-budget" or "admission-policy-review" or "admission-cooldown" or "admission-busy" or "throttled" or "maintenance";

    internal async Task<MarketplaceHttpResult> Call(MarketplaceCallKind kind, bool read, Func<CancellationToken, Task<MarketplaceHttpResult>> send,
        CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var gate = Query(connection, null, "SELECT pg_try_advisory_lock(471139,$1)", Lock);
        if (await gate.ExecuteScalarAsync(token) is not true)
            return new(false, null, null, "admission-busy", DateTime.UtcNow.AddSeconds(1));
        try
        {
            var id = Guid.NewGuid();
            await using (var tx = await connection.BeginTransactionAsync(token))
            {
                await Migration.CheckWithin(connection, tx, token);
                var state = await Budget(connection, tx, token);
                if (state.PolicyConfirmationRequired)
                    return new(false, null, null, state.Cooldown is null ? "admission-policy-review" : "admission-cooldown", state.Cooldown);
                var budget = kind == MarketplaceCallKind.Order ? state.NextOrder : state.NextOther;
                var next = Later(state.Cooldown, budget);
                if (next is not null)
                    return new(false, null, null, state.Cooldown is not null ? "admission-cooldown" : "admission-budget", next);
                if (!read && state.RecoveryReadRequired)
                    return new(false, null, null, "admission-recovery");

                await using var insert = Query(connection, tx, "INSERT INTO brickvault.sim_marketplace_calls(id,kind,is_read) VALUES ($1,$2,$3)", id,
                    kind switch { MarketplaceCallKind.Order => "order", MarketplaceCallKind.Confirmation => "confirmation", _ => "background" }, read);
                await insert.ExecuteNonQueryAsync(token);
                // Consume headroom before sending. A process loss after this point cannot refund an uncertain call.
                await tx.CommitAsync(token);
            }

            MarketplaceHttpResult result;
            try { result = await send(token); }
            catch (OperationCanceledException) when (token.IsCancellationRequested)
            {
                await Outcome(connection, id, null, "interrupted", 0, CancellationToken.None);
                throw;
            }
            var outcome = result.Failure switch
            {
                "throttled" => "throttled", "maintenance" => "maintenance", "unavailable" => "unavailable",
                "invalid-response" or "simulator_identity_unverified" => "invalid-response",
                _ when result.StatusCode == 503 => "unavailable", _ => "response"
            };
            var delay = await CooldownDelay(connection, result.RetryAfter, outcome, CancellationToken.None);
            var until = await Outcome(connection, id, result.StatusCode, outcome, delay, CancellationToken.None);
            return result with { NextEligibleAt = until };
        }
        finally
        {
            await using var unlock = Query(connection, null, "SELECT pg_advisory_unlock(471139,$1)", Lock);
            await unlock.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    internal async Task Configure(int limit, int reserve, bool confirmRestoredPolicy, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var gate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,$1)", Lock);
        await gate.ExecuteNonQueryAsync(token);
        var confirmed = confirmRestoredPolicy ? PolicyGeneration() ??
            throw new StartupFault("restored_marketplace_policy_not_required") : (Guid?)null;
        await using var update = Query(connection, tx, """
            INSERT INTO brickvault.sim_marketplace_policy(daily_limit,order_reserve,recovery_policy_generation)
            VALUES ($1,$2,$3)
            ON CONFLICT (singleton) DO UPDATE SET
                daily_limit=EXCLUDED.daily_limit,order_reserve=EXCLUDED.order_reserve,
                recovery_policy_generation=COALESCE(EXCLUDED.recovery_policy_generation,sim_marketplace_policy.recovery_policy_generation)
            """, limit, reserve, Nullable(NpgsqlDbType.Uuid, confirmed));
        await update.ExecuteNonQueryAsync(token);
        await tx.CommitAsync(token);
    }

    private sealed record BudgetState(DateTime At, int Limit, int Reserve, int Daily, int Rolling,
        DateTime? Cooldown, DateTime? NextOrder, DateTime? NextOther, bool RecoveryReadRequired, bool UnknownHistoryHold, bool PolicyConfirmationRequired);

    private static async Task<BudgetState> Budget(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token) =>
        (await Rows(connection, tx, """
            WITH clock AS (SELECT statement_timestamp() AS now), policy AS (
                SELECT COALESCE(p.daily_limit,$1) AS daily_limit, COALESCE(p.order_reserve,$2) AS order_reserve, clock.now,
                    $4 IS NOT NULL AND p.recovery_policy_generation IS DISTINCT FROM $4 AS confirm_required
                FROM clock LEFT JOIN brickvault.sim_marketplace_policy p ON p.singleton
            ), volume AS (
                SELECT count(*)::int AS rolling, count(*) FILTER (
                    WHERE started_at >= date_trunc('day',p.now,'UTC'))::int AS daily
                FROM brickvault.sim_marketplace_calls c CROSS JOIN policy p WHERE c.started_at > p.now-interval '24 hours'
            ), recent_cooldown AS (
                SELECT greatest(max(cooldown_until),$3) AS ended FROM brickvault.sim_marketplace_call_outcomes
            )
            SELECT p.now,p.daily_limit,p.order_reserve,v.daily,v.rolling,
                CASE WHEN x.ended>p.now THEN x.ended END,
                CASE WHEN v.rolling>=p.daily_limit THEN (SELECT c.started_at+interval '24 hours'
                    FROM brickvault.sim_marketplace_calls c WHERE c.started_at>p.now-interval '24 hours'
                    ORDER BY c.started_at OFFSET (v.rolling-p.daily_limit) LIMIT 1) END,
                CASE WHEN v.rolling>=p.daily_limit-p.order_reserve THEN (SELECT c.started_at+interval '24 hours'
                    FROM brickvault.sim_marketplace_calls c WHERE c.started_at>p.now-interval '24 hours'
                    ORDER BY c.started_at OFFSET (v.rolling-p.daily_limit+p.order_reserve) LIMIT 1) END,
                x.ended IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM brickvault.sim_marketplace_call_outcomes o JOIN brickvault.sim_marketplace_calls c ON c.id=o.call_id
                    WHERE c.is_read AND o.outcome='response' AND o.http_status=200 AND o.finished_at>=x.ended),
                COALESCE($3>p.now,false),p.confirm_required
            FROM policy p CROSS JOIN volume v CROSS JOIN recent_cooldown x
            """, r => new BudgetState(r.GetDateTime(0), r.GetInt32(1), r.GetInt32(2), r.GetInt32(3), r.GetInt32(4),
                Optional<DateTime>(r, 5), Optional<DateTime>(r, 6), Optional<DateTime>(r, 7), r.GetBoolean(8), r.GetBoolean(9), r.GetBoolean(10)),
                token, DefaultLimit, DefaultReserve,
                Nullable(NpgsqlDbType.TimestampTz, RecoveryBoundary("BV_MARKETPLACE_RECOVERY_UNTIL")),
                Nullable(NpgsqlDbType.Uuid, PolicyGeneration()))).Single();

    private static DateTime? Later(DateTime? first, DateTime? second) =>
        first is null || second > first ? second : first;

    internal static async Task<int> OrderDelay(NpgsqlConnection connection, int maximum, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var state = await Budget(connection, tx, token);
        if (state.PolicyConfirmationRequired) return maximum;
        var next = Later(state.Cooldown, state.NextOrder);
        return next is DateTime time ? (int)Math.Clamp(Math.Ceiling((time - state.At).TotalSeconds), 1, maximum) : 0;
    }

    private static async Task<int> CooldownDelay(NpgsqlConnection connection, TimeSpan? retry, string outcome, CancellationToken token)
    {
        if (outcome is not ("unavailable" or "throttled" or "maintenance")) return 0;
        var recent = await Rows(connection, null, """
            SELECT outcome FROM brickvault.sim_marketplace_call_outcomes ORDER BY finished_at DESC LIMIT 8
            """, row => row.GetString(0), token);
        var streak = recent.TakeWhile(value => value is "unavailable" or "throttled" or "maintenance").Count() + 1;
        // Short isolated transport failures still retain their evidence. Three consecutive failures open the circuit.
        return outcome == "unavailable" && streak < 3 ? 0 : BackoffSeconds(streak, retry);
    }

    internal static int BackoffSeconds(int streak, TimeSpan? retry)
    {
        var fallback = Math.Min(300, 2 << Math.Clamp(streak, 1, 8)) + Random.Shared.Next(0, 4);
        return Math.Max(fallback, (int)Math.Clamp(Math.Ceiling(retry?.TotalSeconds ?? 0), 0, 86400));
    }

    private static async Task<DateTime?> Outcome(NpgsqlConnection connection, Guid id, int? code, string outcome, int delay,
        CancellationToken token)
    {
        await using var query = Query(connection, null, """
            INSERT INTO brickvault.sim_marketplace_call_outcomes(call_id,http_status,outcome,cooldown_until)
            VALUES ($1,$2,$3,CASE WHEN $4>0 THEN clock_timestamp()+make_interval(secs=>$4) END) RETURNING cooldown_until
            """, id, Nullable(NpgsqlDbType.Integer, code), outcome, delay);
        return (await query.ExecuteScalarAsync(token)) as DateTime?;
    }

    internal async Task<MarketplaceUsage> Usage(CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var state = await Budget(connection, tx, token);
        var counts = (await Rows(connection, tx, $"""
            WITH discovered AS (
                SELECT j.order_id::bigint AS order_id,min(s.recorded_at) AS first_seen
                FROM brickvault.sim_order_scan_scopes s CROSS JOIN LATERAL jsonb_array_elements_text(s.order_ids) j(order_id)
                WHERE s.status='read' GROUP BY j.order_id::bigint
            ), intake AS (
                SELECT d.first_seen, exists(SELECT 1 FROM brickvault.sim_order_revisions v WHERE v.order_id=d.order_id) accepted,
                    (SELECT a.status IN ('review','interrupted') FROM brickvault.sim_order_read_requests r
                     JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                     WHERE r.order_id=d.order_id AND a.status IN {OrderRevisions.ReviewDecisionStatuses}
                     ORDER BY r.sequence_no DESC LIMIT 1) AS review FROM discovered d
            )
            SELECT count(*) FILTER (WHERE NOT accepted)::int,min(first_seen) FILTER (WHERE NOT accepted),
                count(*) FILTER (WHERE review)::int,
                (SELECT max(greatest(y.recorded_at,n.recorded_at)) FROM brickvault.sim_order_scan_scopes y
                 JOIN brickvault.sim_order_scan_scopes n ON n.scan_id=y.scan_id AND NOT n.filed AND n.status='read'
                 WHERE y.filed AND y.status='read') FROM intake
            """, r => (Awaiting: r.GetInt32(0), Oldest: Optional<DateTime>(r, 1), Review: r.GetInt32(2), Complete: Optional<DateTime>(r, 3)), token)).Single();
        return new("bricklink-simulator", state.At, state.Limit, state.Reserve, state.Daily, state.Rolling,
            state.UnknownHistoryHold || state.PolicyConfirmationRequired ? 0 : Math.Max(0, state.Limit - state.Rolling),
            state.UnknownHistoryHold || state.PolicyConfirmationRequired ? 0 : Math.Max(0, state.Limit - state.Reserve - state.Rolling),
            state.Cooldown, state.RecoveryReadRequired, state.PolicyConfirmationRequired,
            state.PolicyConfirmationRequired ? null : Later(state.Cooldown, state.NextOrder),
            state.PolicyConfirmationRequired ? null : Later(state.Cooldown, state.NextOther), counts.Awaiting, counts.Oldest, counts.Review, counts.Complete);
    }
}
