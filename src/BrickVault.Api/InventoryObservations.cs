using System.Data;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record InventoryScopeRead(string Scope, string Status, DateTime? ObservedAt, int? LotCount, string? Reason);
internal sealed record InventorySweepSummary(Guid Id, DateTime StartedAt, DateTime? FinishedAt, string Status,
    IReadOnlyList<InventoryScopeRead> Scopes);
internal sealed record InventoryObservationPage(string Source, InventorySweepSummary? LatestComplete,
    IReadOnlyList<InventorySweepSummary> Attempts, Guid? NextBefore);
internal sealed record InventorySweepDetail(string Source, InventorySweepSummary Attempt, IReadOnlyList<ObservedInventoryLot> Lots);

internal sealed class InventoryObservations(NpgsqlDataSource db)
{
    private const string Source = "bricklink-simulator";
    private static readonly string[] Scopes = ["Y", "S"];
    private const string One = "SELECT * FROM brickvault.sim_inventory_sweeps WHERE id=$1";

    internal async Task<InventoryObservationPage> Page(Guid? before, int limit, CancellationToken token)
    {
        if (limit is < 1 or > 100) throw new Fault(400, "invalid_page", "Choose a limit from 1 to 100.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        long? sequence = null;
        if (before.HasValue)
        {
            await using var cursor = Query(connection, tx, "SELECT sequence_no FROM brickvault.sim_inventory_sweeps WHERE id=$1", before.Value);
            sequence = await cursor.ExecuteScalarAsync(token) as long? ?? throw Missing();
        }
        var attempts = await Summaries(connection, tx, """
            SELECT * FROM brickvault.sim_inventory_sweeps WHERE $1::bigint IS NULL OR sequence_no<$1
            ORDER BY sequence_no DESC LIMIT $2
            """, token, Nullable(NpgsqlDbType.Bigint, sequence), limit + 1);
        var latest = await Summaries(connection, tx, """
            SELECT s.* FROM brickvault.sim_inventory_sweeps s JOIN brickvault.sim_inventory_scopes y ON y.sweep_id=s.id
                AND y.scope='Y' AND y.status='read' JOIN brickvault.sim_inventory_scopes stock ON stock.sweep_id=s.id
                AND stock.scope='S' AND stock.status='read' ORDER BY s.sequence_no DESC LIMIT 1
            """, token);
        Guid? next = null;
        if (attempts.Count > limit)
        {
            attempts.RemoveAt(limit);
            next = attempts[^1].Id;
        }
        await tx.CommitAsync(token);
        return new(Source, latest.SingleOrDefault(), attempts, next);
    }

    internal async Task<InventorySweepDetail> Detail(Guid id, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var attempt = (await Summaries(connection, tx, One, token, id)).SingleOrDefault() ?? throw Missing();
        var lots = await Rows(connection, tx, """
            SELECT inventory_id::text,scope,item_number,item_type,condition,completeness,color_id,quantity,
                   description,stock_room_id
            FROM brickvault.sim_inventory_lots l WHERE sweep_id=$1 ORDER BY (scope='Y') DESC,l.inventory_id
            """, r => new ObservedInventoryLot(r.GetString(0), r.GetString(1), r.GetString(2), r.GetString(3), r.GetString(4),
                r.IsDBNull(5) ? null : r.GetString(5), r.GetInt32(6), r.GetInt32(7), r.GetString(8), r.GetString(1) == "S",
                r.IsDBNull(9) ? null : r.GetString(9)), token, id);
        await tx.CommitAsync(token);
        return new(Source, attempt, lots);
    }

    private static Fault Missing() => new(404, "unknown_inventory_sweep", "The selected inventory sweep could not be found.");

    private static async Task<List<InventorySweepSummary>> Summaries(NpgsqlConnection connection, NpgsqlTransaction? tx,
        string selection, CancellationToken token, params object[] args)
    {
        var rows = await Rows(connection, tx, $"""
            WITH requested AS ({selection})
            SELECT s.id,s.started_at,k.scope,r.status,r.recorded_at,r.reason,
                CASE WHEN r.status='read' THEN (SELECT count(*)::integer FROM brickvault.sim_inventory_lots l
                    WHERE l.sweep_id=s.id AND l.scope=k.scope) END
            FROM requested s CROSS JOIN (VALUES ('Y',1),('S',2)) k(scope,ordinal)
            LEFT JOIN brickvault.sim_inventory_scopes r ON r.sweep_id=s.id AND r.scope=k.scope
            ORDER BY s.sequence_no DESC,k.ordinal
            """, r =>
            {
                var status = r.IsDBNull(3) ? "pending" : r.GetString(3);
                var recorded = Optional<DateTime>(r, 4);
                var scope = new InventoryScopeRead(r.GetString(2), status, status is "read" or "failed" ? recorded : null,
                    Optional<int>(r, 6), r.IsDBNull(5) ? null : r.GetString(5));
                return (Id: r.GetGuid(0), Started: r.GetDateTime(1), Recorded: recorded, Scope: scope);
            }, token, args);
        return rows.GroupBy(row => (row.Id, row.Started)).Select(group =>
        {
            var scopes = group.Select(row => row.Scope).ToList();
            var status = scopes.Any(scope => scope.Status == "pending") ? "unfinished" :
                scopes.All(scope => scope.Status == "read") ? "complete" : "incomplete";
            return new InventorySweepSummary(group.Key.Id, group.Key.Started,
                status == "unfinished" ? null : group.Max(row => row.Recorded), status, scopes);
        }).ToList();
    }

    internal async Task<InventorySweepSummary> Observe(Guid id, SimulatedInventoryClient simulator, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        // One reader of the simulated store at a time, including across scoped PostgreSQL transactions.
        // A disconnected collector releases this session lock even if it died between the two reads.
        await using var gate = Query(connection, null, "SELECT pg_advisory_lock(471139, 63)");
        await gate.ExecuteNonQueryAsync(token);
        try
        {
            var existing = await Start(connection, id, token);
            if (existing is not null) return existing;
            var earlier = new HashSet<string>();
            foreach (var scope in Scopes)
            {
                var observation = await simulator.Read(scope, earlier, token);
                await Record(connection, id, scope, observation, token);
                if (observation.Failure is not null) break;
                foreach (var lot in observation.Lots) earlier.Add(lot.InventoryId);
            }
            return (await Summaries(connection, null, One, token, id)).Single();
        }
        finally
        {
            await using var release = Query(connection, null, "SELECT pg_advisory_unlock(471139, 63)");
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    private static async Task<InventorySweepSummary?> Start(NpgsqlConnection connection, Guid id, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var existing = (await Summaries(connection, tx, One, token, id)).SingleOrDefault();
        if (existing?.FinishedAt is not null) return existing;
        // Only the newest attempt can have missing scope receipts while this session owns the lock.
        // Close an abandoned attempt without combining readings across a process restart.
        await using var close = Query(connection, tx, """
            INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status,reason)
            SELECT last.id,k.scope,'interrupted','interrupted' FROM
                (SELECT id FROM brickvault.sim_inventory_sweeps ORDER BY sequence_no DESC LIMIT 1) last
            CROSS JOIN (VALUES ('Y'),('S')) k(scope)
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_inventory_scopes done WHERE done.sweep_id=last.id AND done.scope=k.scope)
            """);
        await close.ExecuteNonQueryAsync(token);
        if (existing is not null)
            existing = (await Summaries(connection, tx, One, token, id)).Single();
        else
        {
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no)
                SELECT $1,COALESCE(max(sequence_no),0)+1 FROM brickvault.sim_inventory_sweeps
                """, id);
            await insert.ExecuteNonQueryAsync(token);
        }
        await tx.CommitAsync(token);
        return existing;
    }

    private static async Task Record(NpgsqlConnection connection, Guid id, string scope, ScopeObservation observation,
        CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var receipt = Query(connection, tx, """
            INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status,reason) VALUES ($1,$2,$3,$4)
            """, id, scope, observation.Failure is null ? "read" : "failed", Nullable(NpgsqlDbType.Text, observation.Failure));
        await receipt.ExecuteNonQueryAsync(token);
        if (observation.Lots.Count > 0)
        {
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.sim_inventory_lots(sweep_id,scope,inventory_id,item_number,item_type,condition,
                    completeness,color_id,quantity,description,stock_room_id)
                SELECT $1,$2,"inventoryId"::bigint,"itemNumber","itemType",condition,completeness,"colorId",quantity,description,"stockRoomId"
                FROM jsonb_to_recordset($3) AS lots("inventoryId" text,"itemNumber" text,"itemType" text,condition text,
                    completeness text,"colorId" integer,quantity integer,description text,"stockRoomId" text)
                """, id, scope, Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(observation.Lots, Wire.Json)));
            await insert.ExecuteNonQueryAsync(token);
        }
        if (scope == "Y" && observation.Failure is not null)
        {
            await using var skipped = Query(connection, tx, """
                INSERT INTO brickvault.sim_inventory_scopes(sweep_id,scope,status) VALUES ($1,'S','unread')
                """, id);
            await skipped.ExecuteNonQueryAsync(token);
        }
        await tx.CommitAsync(token);
    }
}
