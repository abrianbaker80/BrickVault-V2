using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ScheduledOrderContents(OrderReadAttempt? Attempt, int RetryAfterSeconds);

internal sealed class OrderRevisions(NpgsqlDataSource db)
{
    private const string Source = "bricklink-simulator";
    // Stale and in-flight reads leave the last decision in effect in both the queue and detail view.
    internal const string ReviewDecisionStatuses = "('accepted','unchanged','review','interrupted')";
    private const string AttemptColumns = """
        SELECT r.id,r.order_id::text,r.started_at,a.finished_at,COALESCE(a.status,'pending'),a.reason,a.stage,
            COALESCE(a.simulator_revision,h.simulator_revision),a.revision,h.simulator_revision,a.items_simulator_revision
        FROM brickvault.sim_order_read_requests r LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
        LEFT JOIN brickvault.sim_order_read_headers h ON h.request_id=r.id
        """;
    private const string RevisionColumns = """
        SELECT revision,simulator_revision,observed_at,request_id,status,total_count,unique_count,batch_count
        """;

    internal static bool ParseOrderId(string value, out long id) =>
        long.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out id) && id > 0 &&
        id.ToString(CultureInfo.InvariantCulture) == value;

    internal async Task<OrderRevisionPage> Get(string orderId, int? revision, CancellationToken token)
    {
        if (!ParseOrderId(orderId, out var id)) throw new Fault(400, "invalid_order_id", "Choose a positive decimal order ID.");
        if (revision is < 1) throw new Fault(400, "invalid_order_revision", "Choose a positive order revision number.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        if (!await IsKnown(connection, tx, id, token))
            throw new Fault(404, "unknown_discovered_order", "The selected order has no discovery observation.");

        var attempts = await Rows(connection, tx, AttemptColumns + """

            WHERE r.order_id=$1 ORDER BY r.sequence_no DESC LIMIT 50
            """, Attempt, token, id);
        var review = (await Rows(connection, tx, AttemptColumns + $"""

            WHERE r.order_id=$1 AND a.status IN {ReviewDecisionStatuses} ORDER BY r.sequence_no DESC LIMIT 1
            """, Attempt, token, id)).SingleOrDefault();
        var summaries = await Rows(connection, tx, RevisionColumns + """

            FROM brickvault.sim_order_revisions WHERE order_id=$1 ORDER BY revision DESC LIMIT 50
            """, RevisionSummary, token, id);
        var selected = await Revision(connection, tx, id, revision, token);
        if (revision.HasValue && selected is null)
            throw new Fault(404, "unknown_order_revision", "The selected order revision does not exist.");
        var previous = selected?.Revision > 1 ? await Revision(connection, tx, id, selected.Revision - 1, token) : null;
        await tx.CommitAsync(token);
        return new(Source, orderId, attempts.FirstOrDefault(), review?.Status is "review" or "interrupted" ? review : null,
            attempts, summaries, selected, previous);
    }

    internal async Task<OrderReadAttempt> Read(long orderId, Guid requestId, SimulatedOrderDetailClient simulator, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        // An ordered collector session owns recovery, the two HTTP responses and the final append.
        await using var gate = Query(connection, null, "SELECT pg_advisory_lock(471139, 65)");
        await gate.ExecuteNonQueryAsync(token);
        try
        {
            return await Collect(connection, orderId, requestId, null, simulator, token);
        }
        finally
        {
            await using var release = Query(connection, null, "SELECT pg_advisory_unlock(471139, 65)");
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    internal async Task<ScheduledOrderContents> ReadIfDue(int interval, SimulatedOrderDetailClient simulator, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var gate = Query(connection, null, "SELECT pg_try_advisory_lock(471139,65)");
        if (await gate.ExecuteScalarAsync(token) is not true) return new(null, 2);
        try
        {
            var delay = await MarketplaceAdmission.OrderDelay(connection, interval, token);
            if (delay > 0) return new(null, delay);
            var due = (await Rows(connection, null, """
                WITH discovered AS (
                    SELECT j.order_id::bigint AS order_id,min(s.recorded_at) AS first_seen
                    FROM brickvault.sim_order_scan_scopes s CROSS JOIN LATERAL jsonb_array_elements_text(s.order_ids) j(order_id)
                    WHERE s.status='read' GROUP BY j.order_id::bigint
                ), candidates AS (
                    SELECT d.order_id,d.first_seen,GREATEST(r.started_at,r.finished_at) AS last_read,
                        h.recorded_at > COALESCE(r.started_at,'-infinity') AS hinted,
                        CASE WHEN v.status IS NULL THEN 'first'
                        WHEN v.status IN ('SHIPPED','RECEIVED','COMPLETED','CANCELLED','CANCELED','ARCHIVED') THEN 'historical'
                        ELSE 'open' END AS lane
                    FROM discovered d
                    LEFT JOIN LATERAL (SELECT status FROM brickvault.sim_order_revisions WHERE order_id=d.order_id
                        ORDER BY revision DESC LIMIT 1) v ON true
                    LEFT JOIN LATERAL (SELECT r.started_at,a.finished_at FROM brickvault.sim_order_read_requests r
                        LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id WHERE r.order_id=d.order_id
                        ORDER BY r.sequence_no DESC LIMIT 1) r ON true
                    LEFT JOIN LATERAL (SELECT recorded_at FROM brickvault.sim_order_collection_hints WHERE order_id=d.order_id
                        ORDER BY recorded_at DESC LIMIT 1) h ON true
                ), due AS (
                    SELECT *, COALESCE(last_read+make_interval(secs=>CASE lane
                        WHEN 'historical' THEN greatest(120,4*$1) WHEN 'open' THEN greatest(30,$1)
                        ELSE greatest(15,$1) END),first_seen) AS due_at FROM candidates
                ), turn AS (
                    SELECT CASE count(*)%5 WHEN 2 THEN 'open' WHEN 4 THEN 'historical' ELSE 'first' END AS lane
                    FROM brickvault.sim_order_read_requests WHERE collection_lane IS NOT NULL
                )
                SELECT d.order_id,d.lane FROM due d CROSS JOIN turn t WHERE d.hinted OR d.due_at<=statement_timestamp()
                ORDER BY (d.lane=t.lane) DESC, CASE d.lane WHEN 'first' THEN 0 WHEN 'open' THEN 1 ELSE 2 END,
                    COALESCE(d.hinted,false) DESC,d.due_at,d.first_seen,d.order_id LIMIT 1
                """, row => (OrderId: row.GetInt64(0), Lane: row.GetString(1)), token, interval)).SingleOrDefault();
            if (due.OrderId == 0) return new(null, Math.Min(15, interval));
            var attempt = await Collect(connection, due.OrderId, Guid.NewGuid(), due.Lane, simulator, token);
            return new(attempt, Random.Shared.Next(2, 5));
        }
        finally
        {
            await using var release = Query(connection, null, "SELECT pg_advisory_unlock(471139,65)");
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    internal async Task<bool> Hint(long orderId, Guid hintId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_collection_hints(id,order_id) VALUES ($1,$2) ON CONFLICT (id) DO NOTHING
            """, hintId, orderId);
        var added = await insert.ExecuteNonQueryAsync(token) == 1;
        if (!added)
        {
            await using var digest = Query(connection, tx, "SELECT order_id FROM brickvault.sim_order_collection_hints WHERE id=$1", hintId);
            if (await digest.ExecuteScalarAsync(token) is not long original || original != orderId)
                throw new StartupFault("order_hint_conflict");
        }
        await tx.CommitAsync(token);
        return added;
    }

    private static async Task<OrderReadAttempt> Collect(NpgsqlConnection connection, long orderId, Guid requestId,
        string? lane, SimulatedOrderDetailClient simulator, CancellationToken token)
    {
        var replay = await Start(connection, orderId, requestId, lane, token);
        if (replay is not null) return replay;
        // The collector owns the order lock across this lookup, both reads, and the
        // verdict. A durably witnessed shipment binds every later amendment to its store.
        await using var source=Query(connection,null,"""
            SELECT store_id FROM brickvault.fulfillment_shipped_revisions WHERE order_id=$1 ORDER BY revision LIMIT 1
            """,orderId);
        var requiredStore=await source.ExecuteScalarAsync(token) as Guid?;
        var result = await simulator.Read(orderId, (version, ct) => RecordHeader(connection, requestId, version, ct), token,requiredStore);
        return await Finish(connection, orderId, requestId, result, token);
    }

    private static async Task<bool> IsKnown(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, CancellationToken token)
    {
        await using var command = Query(connection, tx, """
            SELECT EXISTS (SELECT 1 FROM brickvault.sim_order_scan_scopes
                WHERE status='read' AND order_ids @> jsonb_build_array($1::bigint::text))
            """, orderId);
        return await command.ExecuteScalarAsync(token) is true;
    }

    private static async Task<OrderReadAttempt?> Start(NpgsqlConnection connection, long orderId, Guid requestId, string? lane,
        CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var replay = await ByRequest(connection, tx, requestId, token);
        if (replay is not null && replay.OrderId != orderId.ToString(CultureInfo.InvariantCulture))
            throw new StartupFault("order_request_conflict");
        if (replay is null && !await IsKnown(connection, tx, orderId, token))
            throw new StartupFault("unknown_discovered_order");

        // A stopped collector may leave a pending request. Never attach a new fetch to that UUID.
        await using var close = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_read_attempts(request_id,order_id,status,reason,simulator_revision,header_simulator_revision,revision)
            SELECT r.id,r.order_id,'interrupted','interrupted',h.simulator_revision,h.simulator_revision,(
                SELECT max(revision) FROM brickvault.sim_order_revisions v WHERE v.order_id=r.order_id)
            FROM (SELECT id,order_id FROM brickvault.sim_order_read_requests ORDER BY sequence_no DESC LIMIT 1) r
            LEFT JOIN brickvault.sim_order_read_headers h ON h.request_id=r.id
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_order_read_attempts a WHERE a.request_id=r.id)
            """);
        await close.ExecuteNonQueryAsync(token);
        if (replay is null)
        {
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.sim_order_read_requests(id,order_id,sequence_no,collection_lane)
                SELECT $1,$2,COALESCE(max(sequence_no),0)+1,$3 FROM brickvault.sim_order_read_requests
                """, requestId, orderId, Nullable(NpgsqlDbType.Text, lane));
            await insert.ExecuteNonQueryAsync(token);
        }
        else if (replay.Status == "pending") replay = await ByRequest(connection, tx, requestId, token);
        await tx.CommitAsync(token);
        return replay;
    }

    private static async Task RecordHeader(NpgsqlConnection connection, Guid requestId, int revision, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var command = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_read_headers(request_id,simulator_revision) VALUES ($1,$2)
            """, requestId, revision);
        await command.ExecuteNonQueryAsync(token);
        await tx.CommitAsync(token);
    }

    private static async Task<OrderReadAttempt> Finish(NpgsqlConnection connection, long orderId, Guid requestId,
        OrderReadResult result, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var current = await Revision(connection, tx, orderId, null, token);
        var (observed, coherent) = (await Rows(connection, tx, """
            SELECT max(simulator_revision),max(simulator_revision) FILTER (WHERE status IN ('accepted','unchanged'))
            FROM brickvault.sim_order_read_attempts WHERE order_id=$1 AND reason IS DISTINCT FROM 'shipment-store-unverified'
            """, row => (Optional<int>(row, 0), Optional<int>(row, 1)), token, orderId)).Single();
        var (state, reason, stage) = Decide(result, current, observed, coherent);
        var ordinal = current?.Revision;
        byte[]? termsDigest = null;
        bool appendTerms = false;
        if (result.Snapshot?.Header.Terms is { } incomingTerms && state is "accepted" or "unchanged")
        {
            termsDigest = LotOwnershipRules.Digest("fulfillment-header", incomingTerms);
            if (state == "unchanged" && current is not null)
            {
                await using var prior = Query(connection, tx, """
                    SELECT terms_digest FROM brickvault.fulfillment_order_terms WHERE order_id=$1 AND revision=$2
                    """, orderId, current.Revision);
                var existing = await prior.ExecuteScalarAsync(token) as byte[];
                // An older installation could accept the public order lines without storing an address.
                // Only the exact same provider version can supply the previously omitted terms for that revision.
                if (existing is null && result.SimulatorRevision == current.SimulatorRevision) appendTerms = true;
                else if (existing is null || !existing.SequenceEqual(termsDigest))
                    (state, reason, stage) = existing is not null && result.SimulatorRevision == coherent
                        ? ("review", "revision-conflict", "coherence") : ("accepted", null, null);
            }
        }
        if (state == "accepted" && result.Snapshot is { } snapshot)
        {
            if (current is not null && await ConflictsWithKnownLot(connection, tx, orderId, snapshot, token))
                (state, reason, stage) = ("review", "ambiguous-lot", "coherence");
            else
            {
                ordinal = (ordinal ?? 0) + 1;
                await InsertRevision(connection, tx, orderId, requestId, ordinal.Value, snapshot, token);
                appendTerms = termsDigest is not null;
            }
        }
        if (appendTerms && ordinal is int saved && result.Snapshot?.Header.Terms is { } terms)
        {
            await using var insertTerms = Query(connection, tx, """
                INSERT INTO brickvault.fulfillment_order_terms(order_id,revision,request_id,terms,terms_digest)
                VALUES ($1,$2,$3,$4,$5)
                """, orderId, saved, requestId, Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(terms, Wire.Json)), termsDigest!);
            await insertTerms.ExecuteNonQueryAsync(token);
        }
        await using var outcome = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_read_attempts(request_id,order_id,status,reason,stage,simulator_revision,revision,
                header_simulator_revision,items_simulator_revision)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            """, requestId, orderId, state, Nullable(NpgsqlDbType.Text, reason), Nullable(NpgsqlDbType.Text, stage),
            Nullable(NpgsqlDbType.Integer, result.SimulatorRevision), Nullable(NpgsqlDbType.Integer, ordinal),
            Nullable(NpgsqlDbType.Integer, result.HeaderSimulatorRevision), Nullable(NpgsqlDbType.Integer, result.ItemsSimulatorRevision));
        await outcome.ExecuteNonQueryAsync(token);
        if (state=="accepted" && ordinal is int shipped && current is not null && result.Shipment is {} witness &&
            result.Snapshot is { Header.Status:"SHIPPED" } incoming &&
            (incoming with {Header=incoming.Header with {Status=current.Status}}).Matches(current))
        {
            await using var capture=Query(connection,tx,"SELECT brickvault.witness_local_shipment($1,$2,$3,$4,$5)",
                orderId,shipped,witness.Store.StoreId,witness.Tracking,witness.Store.Token);
            await capture.ExecuteNonQueryAsync(token);
        }
        if (state == "accepted" || (state == "unchanged" && ordinal is int acceptedRevision &&
            await CustomerDemand.NeedsRevalidation(connection, tx, orderId, acceptedRevision, token)))
        {
            var accepted = (await Revision(connection, tx, orderId, ordinal, token))!;
            await CustomerDemand.Reconcile(connection, tx, orderId, accepted, token);
        }
        var attempt = (await ByRequest(connection, tx, requestId, token))!;
        await tx.CommitAsync(token);
        return attempt;
    }

    internal static (string Status, string? Reason, string? Stage) Decide(OrderReadResult result, OrderRevision? current,
        int? observedVersion, int? coherentVersion)
    {
        if (result.Snapshot is not { } incoming) return (MarketplaceAdmission.Deferred(result.Reason) ? "deferred" : "review", result.Reason, result.Stage);
        if (incoming.SimulatorRevision < observedVersion) return ("stale", "older-revision", "coherence");
        if (current is null) return ("accepted", null, null);
        if (incoming.Matches(current)) return ("unchanged", null, null);
        return incoming.SimulatorRevision == coherentVersion ? ("review", "revision-conflict", "coherence") : ("accepted", null, null);
    }

    private static async Task<bool> ConflictsWithKnownLot(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId,
        OrderSnapshot snapshot, CancellationToken token)
    {
        var identities = snapshot.Lines.Select(line => new { line.InventoryId, line.ItemNumber, line.ItemType });
        await using var command = Query(connection, tx, """
            SELECT EXISTS (
                SELECT 1 FROM brickvault.sim_order_revisions r
                CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') known(lot)
                JOIN jsonb_to_recordset($2) AS incoming("inventoryId" text,"itemNumber" text,"itemType" text)
                    ON known.lot->>'inventoryId' = incoming."inventoryId"
                WHERE r.order_id=$1 AND (known.lot->>'itemNumber' IS DISTINCT FROM incoming."itemNumber" OR
                                         known.lot->>'itemType' IS DISTINCT FROM incoming."itemType")
            )
            """, orderId, Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(identities, Wire.Json)));
        return await command.ExecuteScalarAsync(token) is true;
    }

    private static async Task InsertRevision(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, Guid requestId,
        int ordinal, OrderSnapshot snapshot, CancellationToken token)
    {
        var header = snapshot.Header;
        var evidence = new OrderRevisionEvidence(header.DateOrdered, header.Cost, snapshot.Lines);
        await using var command = Query(connection, tx, """
            INSERT INTO brickvault.sim_order_revisions(order_id,revision,simulator_revision,request_id,status,total_count,unique_count,batch_count,evidence)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            """, orderId, ordinal, snapshot.SimulatorRevision, requestId, header.Status, header.TotalCount,
            header.UniqueCount, snapshot.BatchCount, Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(evidence, Wire.Json)));
        await command.ExecuteNonQueryAsync(token);
    }

    private static async Task<OrderReadAttempt?> ByRequest(NpgsqlConnection connection, NpgsqlTransaction tx, Guid requestId,
        CancellationToken token) => (await Rows(connection, tx, AttemptColumns + " WHERE r.id=$1", Attempt, token, requestId)).SingleOrDefault();

    private static OrderReadAttempt Attempt(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetString(1), row.GetDateTime(2),
        Optional<DateTime>(row, 3), row.GetString(4), row.IsDBNull(5) ? null : row.GetString(5), row.IsDBNull(6) ? null : row.GetString(6),
        Optional<int>(row, 7), Optional<int>(row, 8), Optional<int>(row, 9), Optional<int>(row, 10));

    private static OrderRevisionSummary RevisionSummary(NpgsqlDataReader row) => new(row.GetInt32(0), row.GetInt32(1), row.GetDateTime(2),
        row.GetGuid(3), row.GetString(4), row.GetInt32(5), row.GetInt32(6), row.GetInt32(7));

    internal static async Task<OrderRevision?> Revision(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int? revision,
        CancellationToken token) => (await Rows(connection, tx, RevisionColumns + """
        ,evidence FROM brickvault.sim_order_revisions WHERE order_id=$1 AND ($2::integer IS NULL OR revision=$2)
        ORDER BY revision DESC LIMIT 1
        """, row =>
    {
        var evidence = JsonSerializer.Deserialize<OrderRevisionEvidence>(row.GetString(8), Wire.Json)!;
        var summary = RevisionSummary(row);
        return new OrderRevision(summary.Revision, summary.SimulatorRevision, summary.ObservedAt, summary.RequestId,
            summary.Status, summary.TotalCount, summary.UniqueCount, summary.BatchCount, evidence.DateOrdered, evidence.Cost, evidence.Lines);
    }, token, orderId, Nullable(NpgsqlDbType.Integer, revision))).SingleOrDefault();
}
