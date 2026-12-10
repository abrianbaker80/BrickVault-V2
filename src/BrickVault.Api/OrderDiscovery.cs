using System.Data;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OrderDiscoveryScope(bool Filed, string Status, DateTime? ObservedAt, int? OrderCount, string? Reason);
internal sealed record OrderDiscoverySweepSummary(Guid Id, DateTime StartedAt, DateTime? FinishedAt, string Status,
    IReadOnlyList<OrderDiscoveryScope> Scopes);
internal sealed record OrderIntake(int? AcceptedRevision, bool OpenReview);
internal sealed record DiscoveredOrder(string OrderId, DateTime LastSeenAt, bool Filed,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] OrderIntake? Contents);
internal sealed record OrderDiscoveryPage(string Source, OrderDiscoverySweepSummary? LatestComplete,
    OrderDiscoverySweepSummary? LatestAttempt, IReadOnlyList<DiscoveredOrder> Orders, string? NextBefore);
internal sealed record ScheduledOrderDiscoveryResult(OrderDiscoverySweepSummary? Attempt, int RetryAfterSeconds);

internal sealed class OrderDiscovery(NpgsqlDataSource db)
{
    private const string Source = "bricklink-simulator";
    private const string One = "SELECT id, started_at FROM brickvault.sim_order_scans WHERE id=$1";

    internal async Task<OrderDiscoveryPage> Page(string? before, int limit, string? contents, CancellationToken token)
    {
        if (limit is < 1 or > 100) throw new Fault(400, "invalid_page", "Choose a limit from 1 to 100.");
        if (contents is not (null or "all" or "awaiting" or "review"))
            throw new Fault(400, "invalid_contents_filter", "Choose all, awaiting or review for order contents.");
        long? cursor = null;
        if (before is not null)
        {
            if (!long.TryParse(before, NumberStyles.None, CultureInfo.InvariantCulture, out var value) || value < 1 ||
                value.ToString(CultureInfo.InvariantCulture) != before)
                throw new Fault(400, "invalid_page", "Choose a positive decimal order ID as the page cursor.");
            cursor = value;
        }

        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var latestAttempt = await Summary(connection, tx, """
            SELECT id, started_at FROM brickvault.sim_order_scans ORDER BY sequence_no DESC LIMIT 1
            """, token);
        var latestComplete = await Summary(connection, tx, """
            SELECT s.id, s.started_at FROM brickvault.sim_order_scans s
            JOIN brickvault.sim_order_scan_scopes unfiled ON unfiled.scan_id=s.id AND NOT unfiled.filed AND unfiled.status='read'
            JOIN brickvault.sim_order_scan_scopes filed ON filed.scan_id=s.id AND filed.filed AND filed.status='read'
            ORDER BY s.sequence_no DESC LIMIT 1
            """, token);
        var orders = await Rows(connection, tx, $"""
            WITH sightings AS (
                SELECT DISTINCT ON (seen.order_id::bigint) seen.order_id::bigint AS order_id, r.recorded_at, r.filed
                FROM brickvault.sim_order_scans s
                JOIN brickvault.sim_order_scan_scopes r ON r.scan_id=s.id AND r.status='read'
                CROSS JOIN LATERAL jsonb_array_elements_text(r.order_ids) seen(order_id)
                WHERE $1::bigint IS NULL OR seen.order_id::bigint < $1
                ORDER BY seen.order_id::bigint DESC, s.sequence_no DESC, r.filed DESC
            )
            SELECT s.order_id::text, s.recorded_at, s.filed, accepted.revision, COALESCE(decision.open_review, false)
            FROM sightings s
            LEFT JOIN LATERAL (
                SELECT v.revision FROM brickvault.sim_order_revisions v
                WHERE v.order_id=s.order_id AND $3::text IS NOT NULL ORDER BY v.revision DESC LIMIT 1
            ) accepted ON true
            LEFT JOIN LATERAL (
                SELECT a.status IN ('review','interrupted') AS open_review
                FROM brickvault.sim_order_read_requests r
                JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                WHERE r.order_id=s.order_id AND $3::text IS NOT NULL AND a.status IN {OrderRevisions.ReviewDecisionStatuses}
                ORDER BY r.sequence_no DESC LIMIT 1
            ) decision ON true
            WHERE $3::text IS NULL OR $3='all' OR ($3='awaiting' AND accepted.revision IS NULL)
                OR ($3='review' AND decision.open_review)
            ORDER BY s.order_id DESC LIMIT $2
            """, r => new DiscoveredOrder(r.GetString(0), r.GetDateTime(1), r.GetBoolean(2),
                contents is null ? null : new(r.IsDBNull(3) ? null : r.GetInt32(3), r.GetBoolean(4))),
            token, Nullable(NpgsqlDbType.Bigint, cursor), limit + 1, Nullable(NpgsqlDbType.Text, contents));
        string? next = null;
        if (orders.Count > limit)
        {
            orders.RemoveAt(limit);
            next = orders[^1].OrderId;
        }
        await tx.CommitAsync(token);
        return new(Source, latestComplete, latestAttempt, orders, next);
    }

    internal async Task<OrderDiscoverySweepSummary> Discover(Guid id, SimulatedOrderClient simulator, CancellationToken token) =>
        (await Scan(id, simulator, null, token)).Attempt!;

    internal Task<ScheduledOrderDiscoveryResult> DiscoverIfDue(SimulatedOrderClient simulator, int seconds, CancellationToken token) =>
        Scan(Guid.NewGuid(), simulator, seconds, token);

    private async Task<ScheduledOrderDiscoveryResult> Scan(Guid id, SimulatedOrderClient simulator, int? seconds, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        // The session lock serializes the two reads without keeping a database transaction open during HTTP.
        await using var gate = Query(connection, null, seconds.HasValue
            ? "SELECT pg_try_advisory_lock(471139, 64)" : "SELECT pg_advisory_lock(471139, 64)");
        if (seconds.HasValue)
        {
            if (await gate.ExecuteScalarAsync(token) is not true) return new(null, 5);
        }
        else await gate.ExecuteNonQueryAsync(token);
        try
        {
            if (seconds is int interval)
            {
                var remaining = await UntilDue(connection, interval, token);
                if (remaining > 0) return new(null, remaining);
                var delay = await MarketplaceAdmission.OrderDelay(connection, interval, token);
                if (delay > 0) return new(null, delay);
            }
            var replay = await Start(connection, id, token);
            if (replay is not null) return new(replay, 0);

            foreach (var filed in new[] { false, true })
            {
                var observation = await simulator.Read(filed, token);
                await Record(connection, id, filed, observation, token);
            }
            return new((await Summary(connection, null, One, token, id))!, seconds ?? 0);
        }
        finally
        {
            await using var release = Query(connection, null, "SELECT pg_advisory_unlock(471139, 64)");
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    private static async Task<int> UntilDue(NpgsqlConnection connection, int interval, CancellationToken token)
    {
        // Use the database clock and the latest actual work, including failures. Interruption receipts only
        // close abandoned scans, so recovering one does not make the next collector wait for a new interval.
        await using var query = Query(connection, null, """
            SELECT COALESCE((
                SELECT LEAST($1, GREATEST(0, ceil(extract(epoch FROM (
                    GREATEST(s.started_at, (SELECT max(r.recorded_at) FROM brickvault.sim_order_scan_scopes r
                        WHERE r.scan_id=s.id AND r.status IN ('read','failed')))
                    + make_interval(secs => $1) - clock_timestamp()
                )))))::integer
                FROM brickvault.sim_order_scans s ORDER BY s.sequence_no DESC LIMIT 1
            ), 0)
            """, interval);
        return (int)(await query.ExecuteScalarAsync(token))!;
    }

    private static async Task<OrderDiscoverySweepSummary?> Start(NpgsqlConnection connection, Guid id, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        // A previous session may have stopped after committing either the scan or its first read.
        // Close its missing receipts before starting another scan or returning a replay.
        await using var close = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_scan_scopes(scan_id,filed,status,reason)
            SELECT last.id,k.filed,'interrupted','interrupted'
            FROM (SELECT id FROM brickvault.sim_order_scans ORDER BY sequence_no DESC LIMIT 1) last
            CROSS JOIN (VALUES (false),(true)) k(filed)
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_order_scan_scopes done WHERE done.scan_id=last.id AND done.filed=k.filed)
            ORDER BY k.filed
            """);
        await close.ExecuteNonQueryAsync(token);
        var replay = await Summary(connection, tx, One, token, id);
        if (replay is null)
        {
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.sim_order_scans(id,sequence_no)
                SELECT $1,COALESCE(max(sequence_no),0)+1 FROM brickvault.sim_order_scans
                """, id);
            await insert.ExecuteNonQueryAsync(token);
        }
        await tx.CommitAsync(token);
        return replay;
    }

    private static async Task Record(NpgsqlConnection connection, Guid id, bool filed, OrderScopeObservation observation,
        CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var ids = observation.OrderIds is null ? null : JsonSerializer.Serialize(observation.OrderIds, Wire.Json);
        await using var receipt = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_scan_scopes(scan_id,filed,status,reason,order_ids) VALUES ($1,$2,$3,$4,$5)
            """, id, filed, observation.Failure is null ? "read" : "failed",
            Nullable(NpgsqlDbType.Text, observation.Failure), Nullable(NpgsqlDbType.Jsonb, ids));
        await receipt.ExecuteNonQueryAsync(token);
        await tx.CommitAsync(token);
    }

    private static async Task<OrderDiscoverySweepSummary?> Summary(NpgsqlConnection connection, NpgsqlTransaction? tx,
        string selection, CancellationToken token, params object[] args)
    {
        var rows = await Rows(connection, tx, $"""
            WITH requested AS ({selection})
            SELECT s.id,s.started_at,k.filed,r.status,r.recorded_at,jsonb_array_length(r.order_ids),r.reason
            FROM requested s CROSS JOIN (VALUES (false),(true)) k(filed)
            LEFT JOIN brickvault.sim_order_scan_scopes r ON r.scan_id=s.id AND r.filed=k.filed
            ORDER BY k.filed
            """, r =>
        {
            var scopeStatus = r.IsDBNull(3) ? "pending" : r.GetString(3);
            var recorded = Optional<DateTime>(r, 4);
            var scope = new OrderDiscoveryScope(r.GetBoolean(2), scopeStatus, scopeStatus is "read" or "failed" ? recorded : null,
                Optional<int>(r, 5), r.IsDBNull(6) ? null : r.GetString(6));
            return (Id: r.GetGuid(0), Started: r.GetDateTime(1), Recorded: recorded, Scope: scope);
        }, token, args);
        if (rows.Count == 0) return null;
        var scopes = rows.Select(row => row.Scope).ToArray();
        var status = scopes.Any(scope => scope.Status == "pending") ? "unfinished" :
            scopes.All(scope => scope.Status == "read") ? "complete" : "incomplete";
        return new(rows[0].Id, rows[0].Started, status == "unfinished" ? null : rows[1].Recorded, status, scopes);
    }
}
