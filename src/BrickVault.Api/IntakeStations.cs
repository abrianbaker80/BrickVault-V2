using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading.RateLimiting;
using Microsoft.AspNetCore.WebUtilities;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;
using static BrickVault.Api.IntakeStationContract;

namespace BrickVault.Api;

internal sealed partial class IntakeStations(NpgsqlDataSource db, GatewaySettings settings) : IDisposable
{
    private const string StationColumns = "id,name,epoch,paired_at,pairing_expires_at,last_seen_at,agent_version,protocol_version,capabilities,revoked_at";
    private const string JobColumns = "id,station_id,kind,state,draft_id,receipt_id,mode,replaces_job_id,created_at,released_at,dispatched_at,execute_before,completed_at,evidence,review_note,tare_job_id";
    private const string LatestTare = """
        SELECT id,state,completed_at,evidence FROM brickvault.intake_station_jobs
        WHERE station_id=$1 AND kind='scale_tare' AND
            ((state='queued' AND queued_until > clock_timestamp()) OR dispatched_at IS NOT NULL)
        ORDER BY dispatched_at DESC NULLS FIRST,created_at DESC,id DESC LIMIT 1
        """;
    private static readonly TimeSpan PairingLife = TimeSpan.FromMinutes(10);
    private static readonly TimeSpan Liveness = TimeSpan.FromSeconds(20);
    private static readonly TimeSpan QueueLife = TimeSpan.FromSeconds(30);
    private static readonly TimeSpan ExecuteWindow = TimeSpan.FromSeconds(45);
    private static readonly TimeSpan SettleWindow = TimeSpan.FromSeconds(90);
    private static readonly TimeSpan ClockTolerance = TimeSpan.FromSeconds(3);
    private static readonly TimeSpan ReceiptLife = TimeSpan.FromMinutes(10);
    private static readonly TimeSpan HumanPrintReviewDelay = TimeSpan.FromSeconds(45);
    private readonly byte[] epoch = HMACSHA256.HashData(settings.SessionKey,
        Encoding.ASCII.GetBytes($"foundation/intake-station/{settings.WorkspaceId:D}/{settings.IntakeEpoch:D}"));
    private readonly TokenBucketRateLimiter pairingAttempts = new(new TokenBucketRateLimiterOptions
    {
        TokenLimit = 20, TokensPerPeriod = 10, ReplenishmentPeriod = TimeSpan.FromSeconds(10),
        QueueLimit = 0, AutoReplenishment = true
    });

    private sealed record Station(Guid Id, string Name, byte[] Epoch, DateTime? PairedAt, DateTime PairingExpiresAt,
        DateTime? LastSeenAt, string? AgentVersion, int? ProtocolVersion, string[] Capabilities, DateTime? RevokedAt);

    public void Dispose() => pairingAttempts.Dispose();

    internal void LimitPairingAttempts()
    {
        using var lease = pairingAttempts.AttemptAcquire();
        if (!lease.IsAcquired) throw new Fault(429, "station_pairing_rate_limited", "Wait before trying to pair another intake station.");
    }

    private static string NewSecret() => WebEncoders.Base64UrlEncode(RandomNumberGenerator.GetBytes(32));
    private byte[] Digest(string domain, string secret) => HMACSHA256.HashData(settings.SessionKey,
        Encoding.ASCII.GetBytes($"foundation/intake-station/{Convert.ToHexString(epoch)}/{domain}/{secret}"));
    private bool SameEpoch(Station station) => CryptographicOperations.FixedTimeEquals(epoch, station.Epoch);

    private static Station ReadStation(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetString(1), row.GetFieldValue<byte[]>(2),
        Optional<DateTime>(row, 3), row.GetDateTime(4), Optional<DateTime>(row, 5), TextOrNull(row, 6),
        Optional<int>(row, 7), row.GetFieldValue<string[]>(8), Optional<DateTime>(row, 9));

    private static string? TextOrNull(NpgsqlDataReader row, int index) => row.IsDBNull(index) ? null : row.GetString(index);

    private static JsonElement JsonValue(NpgsqlDataReader row, int index) => JsonSerializer.Deserialize<JsonElement>(row.GetString(index), Wire.Json);

    private static StationJobView ReadJob(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetGuid(1), row.GetString(2), row.GetString(3),
        Optional<Guid>(row, 4), Optional<Guid>(row, 5), TextOrNull(row, 6), Optional<Guid>(row, 7), row.GetDateTime(8),
        Optional<DateTime>(row, 9), Optional<DateTime>(row, 10), Optional<DateTime>(row, 11), Optional<DateTime>(row, 12),
        row.IsDBNull(13) ? null : JsonValue(row, 13), TextOrNull(row, 14), Optional<Guid>(row, 15));

    private StationView View(Station station)
    {
        var now = DateTime.UtcNow;
        var state = station.RevokedAt is not null ? "revoked" : !SameEpoch(station) ? "recovery_required" :
            station.PairedAt is null ? (station.PairingExpiresAt > now ? "pairing" : "pairing_expired") :
            station.LastSeenAt > now - Liveness ? "online" : "offline";
        return new StationView(station.Id, station.Name, state, station.LastSeenAt, station.AgentVersion,
            station.ProtocolVersion, station.Capabilities);
    }

    private async Task<Station> OwnerStation(NpgsqlConnection conn, NpgsqlTransaction tx, Guid id, CancellationToken ct) =>
        (await Rows(conn, tx, $"SELECT {StationColumns} FROM brickvault.intake_stations WHERE id=$1 AND workspace_id=$2 FOR UPDATE",
            ReadStation, ct, id, settings.WorkspaceId)).SingleOrDefault() ?? throw Missing();

    private async Task<Station> AgentStation(NpgsqlConnection conn, NpgsqlTransaction tx, string bearer, CancellationToken ct)
    {
        if (!Token(bearer)) throw Credential();
        return (await Rows(conn, tx, $"""
            SELECT {StationColumns} FROM brickvault.intake_stations
            WHERE credential_digest=$1 AND workspace_id=$2 AND epoch=$3 AND revoked_at IS NULL FOR UPDATE
            """, ReadStation, ct, Digest("agent", bearer), settings.WorkspaceId, epoch)).SingleOrDefault() ?? throw Credential();
    }

    public async Task<IReadOnlyList<StationView>> List(CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        return await Rows(conn, null, $"""
            SELECT {StationColumns} FROM brickvault.intake_stations WHERE workspace_id=$1
            ORDER BY (revoked_at IS NOT NULL),created_at DESC,id LIMIT 200
            """, row => View(ReadStation(row)), ct, settings.WorkspaceId);
    }

    public async Task<StationEnrollment> Create(StationCreateRequest request, Guid correlation, CancellationToken ct)
    {
        if (!Text(request.Name, 80)) throw Invalid();
        var id = Guid.NewGuid();
        var code = NewSecret();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = (await Rows(conn, tx, $"""
            INSERT INTO brickvault.intake_stations(id,workspace_id,epoch,name,pairing_digest,pairing_expires_at)
            VALUES($1,$2,$3,$4,$5,clock_timestamp()+$6) RETURNING {StationColumns}
            """, ReadStation, ct, id, settings.WorkspaceId, epoch, request.Name, Digest("pair", code), PairingLife)).Single();
        await Event(conn, tx, id, null, "pairing_created", "operator", correlation, ct);
        await tx.CommitAsync(ct);
        return new StationEnrollment(View(station), code, station.PairingExpiresAt);
    }

    public async Task<StationPairing> Pair(StationPairRequest request, Guid correlation, CancellationToken ct)
    {
        if (!Token(request.PairingCode)) throw Credential();
        CheckVersion(request.ProtocolVersion, request.AgentVersion);
        var raw = NewSecret();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        await using var pair = Query(conn, tx, """
            UPDATE brickvault.intake_stations SET pairing_digest=NULL,credential_digest=$1,
                paired_at=clock_timestamp(),agent_version=$2,protocol_version=$3
            WHERE pairing_digest=$4 AND workspace_id=$5 AND epoch=$6 AND pairing_expires_at > clock_timestamp()
              AND paired_at IS NULL AND revoked_at IS NULL
            RETURNING id
            """, Digest("agent", raw), request.AgentVersion, Protocol, Digest("pair", request.PairingCode), settings.WorkspaceId, epoch);
        if (await pair.ExecuteScalarAsync(ct) is not Guid stationId) throw Credential();
        await Event(conn, tx, stationId, null, "paired", "station", correlation, ct);
        await tx.CommitAsync(ct);
        return new StationPairing(stationId, settings.WorkspaceId, raw, Protocol);
    }

    public async Task<StationView> Revoke(Guid stationId, Guid correlation, CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        if (station.RevokedAt is null)
        {
            await using var revoke = Query(conn, tx, $"""
                UPDATE brickvault.intake_stations SET pairing_digest=NULL,credential_digest=NULL,revoked_at=clock_timestamp()
                WHERE id=$1 RETURNING {StationColumns}
                """, stationId);
            await using (var row = await revoke.ExecuteReaderAsync(ct))
            {
                if (!await row.ReadAsync(ct)) throw Missing();
                station = ReadStation(row);
            }
            await Event(conn, tx, stationId, null, "revoked", "operator", correlation, ct);
        }
        await Reconcile(conn, tx, station, correlation, ct);
        await tx.CommitAsync(ct);
        return View(station);
    }

    private static async Task Event(NpgsqlConnection conn, NpgsqlTransaction tx, Guid stationId, Guid? jobId,
        string name, string actor, Guid correlation, CancellationToken ct)
    {
        await using var command = Query(conn, tx, """
            INSERT INTO brickvault.intake_station_events(id,station_id,job_id,event,actor,correlation_id)
            VALUES ($1,$2,$3,$4,$5,$6)
            """, Guid.NewGuid(), stationId, Nullable(NpgsqlDbType.Uuid, jobId), name, actor, correlation);
        await command.ExecuteNonQueryAsync(ct);
    }

    private async Task Reconcile(NpgsqlConnection conn, NpgsqlTransaction tx, Station station, Guid correlation, CancellationToken ct)
    {
        var current = SameEpoch(station);
        var credentialsLive = current && station.RevokedAt is null;
        var changed = await Rows(conn, tx, $"""
            WITH latest_tare AS ({LatestTare})
            UPDATE brickvault.intake_station_jobs SET
                state=CASE WHEN state='dispatched' OR (NOT $2 AND kind='minifig_label') THEN 'uncertain' ELSE 'cancelled' END,
                completed_at=clock_timestamp()
            WHERE station_id=$1 AND (
                (state IN ('held','queued') AND (NOT $3 OR queued_until <= clock_timestamp() OR
                    (kind='scale_sample' AND NOT EXISTS (SELECT 1 FROM latest_tare t
                        WHERE t.id=tare_job_id AND t.state='succeeded' AND t.completed_at > clock_timestamp()-$5
                            AND (t.evidence->>'sampledAt')::timestamptz > clock_timestamp()-$5)))) OR
                (state='dispatched' AND (NOT $3 OR dispatched_at+$4 <= clock_timestamp())))
            RETURNING id,state
            """, row => (row.GetGuid(0), row.GetString(1)), ct, station.Id, current, credentialsLive, SettleWindow, ReceiptLife);
        foreach (var (id, status) in changed) await Event(conn, tx, station.Id, id, status, "broker", correlation, ct);
    }
}
