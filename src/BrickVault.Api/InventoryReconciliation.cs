using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record InventoryReconciliationCommand
{
    public required Guid CommandId { get; init; }
    public string? InventoryId { get; init; }
}

internal sealed record InventoryReconciliationAttempt(Guid Id, DateTime RequestedAt, DateTime? StartedAt, DateTime? FinishedAt,
    string Status, string? InventoryId, string? TargetStatus, string? Reason, DateTime? NextEligibleAt);

internal sealed record InventoryReconciliationPage(string Source, string CollectorStatus, InventoryReconciliationAttempt? LatestComplete,
    IReadOnlyList<InventoryReconciliationAttempt> Attempts, Guid? NextBefore);

internal sealed record InventoryReconciliationScope(string Scope, long? Quantity, int? LotCount);

internal sealed record InventoryReconciliationLot(string InventoryId, string Scope, string ItemNumber, string ItemType,
    string Condition, string? Completeness, int ColorId, int Quantity, string Description, string? StockRoomId, bool Retained,
    int UnitPriceMinor, SetContents? SetContents, Guid? BindingId, Guid? OfferId);

internal sealed record InventoryReconciliationDetail(string Source, InventoryReconciliationAttempt Attempt,
    IReadOnlyList<InventoryReconciliationScope> Scopes, IReadOnlyList<InventoryReconciliationLot> Lots, string? NextAfter);

internal sealed record InventoryReconciliationWork(Guid? RequestId, string Status, int RetryAfterSeconds);

internal sealed class InventoryReconciliation(NpgsqlDataSource db, MarketplaceAdmission admission)
{
    private const string Source = "bricklink-simulator";
    private const int CollectorLock = 73;
    private const string Attempts = """
        SELECT r.id,r.requested_at,s.started_at,o.finished_at,
            COALESCE(o.status,CASE WHEN s.request_id IS NULL THEN 'queued' ELSE 'running' END),
            r.inventory_id::text,o.target_status,o.reason,o.next_eligible_at
        FROM brickvault.sim_inventory_reconciliation_requests r
        LEFT JOIN brickvault.sim_inventory_reconciliation_starts s ON s.request_id=r.id
        LEFT JOIN brickvault.sim_inventory_reconciliation_outcomes o ON o.request_id=r.id
        """;

    internal async Task<InventoryReconciliationAttempt> Request(HttpContext context, CancellationToken token)
    {
        ((Session)context.Items[typeof(Session)]!).RequireWorkspace(context.Request.Headers);
        if (!context.Request.HasJsonContentType()) throw new Fault(415, "json_required", "Use an application/json content type.");
        var command = await context.Request.ReadFromJsonAsync<InventoryReconciliationCommand>(Wire.Json, token);
        long? inventory = null;
        if (command?.InventoryId is { } raw)
        {
            if (!OrderRevisions.ParseOrderId(raw, out var id)) throw Invalid();
            inventory = id;
        }
        if (command is null || command.CommandId == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var gate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,72)");
        await gate.ExecuteNonQueryAsync(token);
        var existing = (await Rows(connection, tx, Attempts + " WHERE r.id=$1", Attempt, token, command.CommandId)).SingleOrDefault();
        if (existing is not null)
        {
            if (existing.InventoryId != command.InventoryId)
                throw new Fault(409, "inventory_reconciliation_conflict", "That request ID is already recorded for a different inventory selection.");
            return existing;
        }
        await using var count = Query(connection, tx, """
            SELECT count(*) FROM brickvault.sim_inventory_reconciliation_requests r
            WHERE NOT EXISTS(SELECT 1 FROM brickvault.sim_inventory_reconciliation_outcomes o WHERE o.request_id=r.id)
            """);
        if (await count.ExecuteScalarAsync(token) is long pending && pending >= 100)
            throw new Fault(409, "inventory_reconciliation_queue_full", "Wait for existing inventory requests to finish before adding another.");
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.sim_inventory_reconciliation_requests(id,inventory_id) VALUES ($1,$2)
            """, command.CommandId, Nullable(NpgsqlDbType.Bigint, inventory));
        await insert.ExecuteNonQueryAsync(token);
        var created = (await Rows(connection, tx, Attempts + " WHERE r.id=$1", Attempt, token, command.CommandId)).Single();
        await tx.CommitAsync(token);
        return created;
    }

    internal async Task<InventoryReconciliationPage> Page(Guid? before, int limit, CancellationToken token)
    {
        if (limit is < 1 or > 100 || before == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        long? sequence = null;
        if (before is Guid cursor)
        {
            await using var query = Query(connection, tx, "SELECT sequence_no FROM brickvault.sim_inventory_reconciliation_requests WHERE id=$1", cursor);
            sequence = await query.ExecuteScalarAsync(token) as long? ?? throw Missing();
        }
        var attempts = await Rows(connection, tx, Attempts + " WHERE $1::bigint IS NULL OR r.sequence_no<$1 ORDER BY r.sequence_no DESC LIMIT $2",
            Attempt, token, Nullable(NpgsqlDbType.Bigint, sequence), limit + 1);
        var complete = (await Rows(connection, tx, Attempts + " WHERE o.status='complete' AND r.inventory_id IS NULL ORDER BY o.finished_at DESC,r.sequence_no DESC LIMIT 1",
            Attempt, token)).SingleOrDefault();
        Guid? next = null;
        if (attempts.Count > limit)
        {
            attempts.RemoveAt(limit);
            next = attempts[^1].Id;
        }
        return new(Source, CollectorStatus(), complete, attempts, next);
    }

    internal static async Task<(Guid Id, DateTime FinishedAt)?> IssuerEvidence(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid generation, Guid storeId, CancellationToken token)
    {
        // A newer incomplete full sweep cannot be replaced by favorable evidence from an older sweep.
        await using var query = Query(connection, tx, """
            WITH latest AS (SELECT id FROM brickvault.sim_inventory_reconciliation_requests
                            WHERE inventory_id IS NULL ORDER BY sequence_no DESC LIMIT 1)
            SELECT o.request_id,o.finished_at FROM latest r
            JOIN brickvault.sim_inventory_reconciliation_starts s ON s.request_id=r.id
            JOIN brickvault.sim_inventory_reconciliation_outcomes o ON o.request_id=r.id
            WHERE o.status='complete' AND o.restore_generation=$1 AND o.store_id=$2
              AND s.started_at>=statement_timestamp()-interval '5 minutes'
              AND o.finished_at BETWEEN s.started_at AND statement_timestamp()
            """, generation, storeId);
        await using var reader = await query.ExecuteReaderAsync(token);
        return await reader.ReadAsync(token) ? (reader.GetGuid(0), reader.GetDateTime(1)) : null;
    }

    private static string CollectorStatus()
    {
        var path = Environment.GetEnvironmentVariable("BV_INVENTORY_RECONCILIATION_SETTINGS");
        if (string.IsNullOrEmpty(path)) return "disabled";
        try
        {
            using var stream = File.OpenRead(path);
            using var document = JsonDocument.Parse(stream, new JsonDocumentOptions { MaxDepth = 4 });
            var port = document.RootElement.GetProperty("simulatorPort").GetInt32();
            return port is >= 1024 and <= 65535 ? "enabled" : "invalid";
        }
        catch (FileNotFoundException) { return "disabled"; }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or
            KeyNotFoundException or InvalidOperationException or FormatException)
        {
            return "invalid";
        }
    }

    internal async Task<InventoryReconciliationDetail> Detail(Guid id, string? after, int limit, CancellationToken token)
    {
        long cursor = 0;
        if (id == Guid.Empty || limit is < 1 or > 200 || (after is not null && !OrderRevisions.ParseOrderId(after, out cursor))) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var attempt = (await Rows(connection, tx, Attempts + " WHERE r.id=$1", Attempt, token, id)).SingleOrDefault() ?? throw Missing();
        var rows = await Rows(connection, tx, """
            SELECT lot::text FROM brickvault.sim_inventory_reconciliation_outcomes o CROSS JOIN jsonb_array_elements(o.lots) lot
            WHERE o.request_id=$1 AND (lot->>'inventoryId')::bigint>$2 ORDER BY (lot->>'inventoryId')::bigint LIMIT $3
            """, r => JsonSerializer.Deserialize<InventoryReconciliationLot>(r.GetString(0), Wire.Json)!, token, id, cursor, limit + 1);
        string? next = null;
        if (rows.Count > limit)
        {
            rows.RemoveAt(limit);
            next = rows[^1].InventoryId;
        }
        var complete = attempt.Status == "complete" && attempt.InventoryId is null;
        var scopes = await Rows(connection, tx, """
            SELECT k.scope,CASE WHEN $2 THEN COALESCE(sum((lot->>'quantity')::bigint),0)::bigint END,
                CASE WHEN $2 THEN count(lot)::int END FROM (VALUES ('Y',1),('S',2),('B',3),('C',4),('N',5),('R',6)) k(scope,ordinal)
            LEFT JOIN LATERAL (
                SELECT lot FROM brickvault.sim_inventory_reconciliation_outcomes o CROSS JOIN jsonb_array_elements(o.lots) lot
                WHERE o.request_id=$1 AND lot->>'scope'=k.scope AND $2
            ) coverage ON true GROUP BY k.scope,k.ordinal ORDER BY k.ordinal
            """, r => new InventoryReconciliationScope(r.GetString(0), Optional<long>(r, 1),
                Optional<int>(r, 2)), token, id, complete);
        return new(Source, attempt, scopes, rows, next);
    }

    internal async Task<InventoryReconciliationWork> Collect(int port, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var gate = Query(connection, null, "SELECT pg_try_advisory_lock(471139,$1)", CollectorLock);
        if (await gate.ExecuteScalarAsync(token) is not true) return new(null, "busy", 2);
        try
        {
            var request = await Start(connection, token);
            if (request is null) return new(null, "idle", 4);
            using var client = new SimulatedStoreClient(port, admission);
            var pinned = Environment.GetEnvironmentVariable("BV_PUBLICATION_STORE_ID");
            var commissioned = pinned is null ? (Guid?)null : Guid.ParseExact(pinned, "D");
            var reading = request.InventoryId is null
                ? await ReadCoverage(client, commissioned, token) : await ReadTarget(client, request.InventoryId, commissioned, token);
            await Finish(connection, request.Id, reading, token);
            return new(request.Id, reading.Failure is null ? "complete" : "partial", 2);
        }
        finally
        {
            await using var release = Query(connection, null, "SELECT pg_advisory_unlock(471139,$1)", CollectorLock);
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    private static async Task<InventoryReconciliationAttempt?> Start(NpgsqlConnection connection, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var interrupted = Query(connection, tx, """
            INSERT INTO brickvault.sim_inventory_reconciliation_outcomes(request_id,status,target_status,reason,lots)
            SELECT s.request_id,'interrupted',CASE WHEN r.inventory_id IS NOT NULL THEN 'unknown' END,'interrupted','[]'::jsonb
            FROM brickvault.sim_inventory_reconciliation_starts s JOIN brickvault.sim_inventory_reconciliation_requests r ON s.request_id=r.id
            WHERE NOT EXISTS(SELECT 1 FROM brickvault.sim_inventory_reconciliation_outcomes o WHERE o.request_id=s.request_id)
            """);
        await interrupted.ExecuteNonQueryAsync(token);
        var request = (await Rows(connection, tx, Attempts + " WHERE s.request_id IS NULL ORDER BY r.sequence_no LIMIT 1", Attempt, token)).SingleOrDefault();
        if (request is not null)
        {
            await using var insert = Query(connection, tx, "INSERT INTO brickvault.sim_inventory_reconciliation_starts(request_id) VALUES ($1)", request.Id);
            await insert.ExecuteNonQueryAsync(token);
        }
        await tx.CommitAsync(token);
        return request;
    }

    private sealed record Reading(IReadOnlyList<PublicationListing> Listings, string? TargetStatus, string? Failure, DateTime? Next,
        Guid? StoreId = null, Guid? RestoreGeneration = null);

    private static async Task<Reading> ReadCoverage(SimulatedStoreClient client, Guid? commissioned, CancellationToken token)
    {
        var result = await new PublicationWire(client).Read(token, MarketplaceCallKind.Background, commissioned);
        if (result.Failure is null && commissioned is Guid store && result.StoreId == store &&
            Guid.TryParseExact(Environment.GetEnvironmentVariable("BV_PUBLICATION_QUALIFIED_GENERATION"), "D", out var generation))
            return new(result.Listings, null, null, null, store, generation);
        return new(result.Listings, null, result.Failure, result.NextEligibleAt);
    }

    private static async Task<Reading> ReadTarget(SimulatedStoreClient client, string inventoryId, Guid? commissioned, CancellationToken token)
    {
        var response = await client.Send(HttpMethod.Get, "inventories/" + inventoryId, null, MarketplaceCallKind.Background, token, commissioned);
        if (response.Failure is not null || response.Bytes is null || response.StatusCode is not (200 or 404))
            return new([], "unknown", response.Failure ?? "target_unavailable", response.NextEligibleAt);
        try
        {
            using var envelope = JsonDocument.Parse(response.Bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 16 });
            var root = envelope.RootElement;
            var meta = root.GetProperty("meta");
            var data = root.GetProperty("data");
            if (meta.GetProperty("code").GetInt32() != response.StatusCode) throw new InvalidDataException();
            if (commissioned.HasValue && (!meta.TryGetProperty("simulator_id", out var stamp) || stamp.ValueKind != JsonValueKind.String ||
                !stamp.TryGetGuid(out var identity) || identity != commissioned)) return new([], "unknown", "simulator_identity_unverified", null);
            if (meta.GetProperty("inventory_id").GetInt64().ToString(CultureInfo.InvariantCulture) != inventoryId)
                return new([], "unknown", "target_identity_mismatch", null);
            if (response.StatusCode == 404 && data.ValueKind == JsonValueKind.Null) return new([], "missing", null, null);
            if (response.StatusCode != 200) throw new InvalidDataException();
            if (data.ValueKind == JsonValueKind.Array && data.GetArrayLength() > 1) return new([], "unknown", "target_ambiguous", null);
            var lot = PublicationWire.Listing(data);
            if (lot.InventoryId != inventoryId) return new([], "unknown", "target_identity_mismatch", null);
            return new([lot], "observed", null, null);
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException or InvalidDataException or KeyNotFoundException or FormatException)
        {
            return new([], "unknown", "invalid-response", null);
        }
    }

    private static async Task Finish(NpgsqlConnection connection, Guid id, Reading reading, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var identities = reading.Listings.Select(lot => long.Parse(lot.InventoryId!, CultureInfo.InvariantCulture)).ToArray();
        var bindings = (await Rows(connection, tx, """
            SELECT b.inventory_id::text,b.id,b.offer_id FROM brickvault.sim_lot_bindings b
            WHERE b.inventory_id=ANY($1::bigint[]) AND NOT EXISTS(SELECT 1 FROM brickvault.sim_lot_binding_retirements r WHERE r.binding_id=b.id)
            """, r => (InventoryId: r.GetString(0), Binding: (Guid?)r.GetGuid(1), Offer: (Guid?)r.GetGuid(2)), token, identities))
            .ToDictionary(row => row.InventoryId);
        var evidence = reading.Listings.Select(lot =>
        {
            var binding = bindings.GetValueOrDefault(lot.InventoryId!);
            return new InventoryReconciliationLot(lot.InventoryId!, lot.ProviderScope, lot.ItemNumber, lot.ItemType, lot.Condition,
                lot.Completeness, lot.ColorId, lot.Quantity, lot.Terms.Description!, lot.Terms.StockRoomId, lot.Terms.Retain!.Value,
                lot.Terms.UnitPriceMinor!.Value, lot.SetContents, binding.Binding, binding.Offer);
        }).ToArray();
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.sim_inventory_reconciliation_outcomes(request_id,status,target_status,reason,next_eligible_at,lots,store_id,restore_generation)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
            """, id, reading.Failure is null ? "complete" : "partial", Nullable(NpgsqlDbType.Text, reading.TargetStatus),
            Nullable(NpgsqlDbType.Text, reading.Failure), Nullable(NpgsqlDbType.TimestampTz, reading.Next),
            Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(evidence, Wire.Json)),
            Nullable(NpgsqlDbType.Uuid, reading.StoreId), Nullable(NpgsqlDbType.Uuid, reading.RestoreGeneration));
        await insert.ExecuteNonQueryAsync(token);
        await tx.CommitAsync(token);
    }

    private static InventoryReconciliationAttempt Attempt(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetDateTime(1),
        Optional<DateTime>(row, 2), Optional<DateTime>(row, 3), row.GetString(4), Text(row, 5), Text(row, 6), Text(row, 7), Optional<DateTime>(row, 8));
    private static string? Text(NpgsqlDataReader row, int index) => row.IsDBNull(index) ? null : row.GetString(index);
    private static Fault Invalid() => new(400, "invalid_inventory_reconciliation", "Choose a valid request ID, inventory ID or page size.");
    private static Fault Missing() => new(404, "unknown_inventory_reconciliation", "That inventory reconciliation request could not be found.");
}
