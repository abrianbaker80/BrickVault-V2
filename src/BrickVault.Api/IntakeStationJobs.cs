using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;
using static BrickVault.Api.IntakeStationContract;

namespace BrickVault.Api;

internal sealed partial class IntakeStations
{
    public async Task<IReadOnlyList<StationJobView>> Jobs(Guid stationId, Guid? receiptId, Guid correlation, CancellationToken ct)
    {
        if (receiptId == Guid.Empty) throw Invalid();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        await Reconcile(conn, tx, station, correlation, ct);
        var jobs = await Rows(conn, tx, $"""
            SELECT {JobColumns} FROM brickvault.intake_station_jobs WHERE station_id=$1 AND ($2 IS NULL OR receipt_id=$2)
            ORDER BY ($2 IS NULL AND state='held') DESC,created_at DESC,id LIMIT 100
            """, ReadJob, ct, stationId, Nullable(NpgsqlDbType.Uuid, receiptId));
        await tx.CommitAsync(ct);
        return jobs;
    }

    public async Task<IReadOnlyList<StationJobView>> LabelHistory(Guid receiptId, Guid correlation, CancellationToken ct)
    {
        if (receiptId == Guid.Empty) throw Invalid();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var stations = await Rows(conn, tx, $"""
            SELECT {StationColumns} FROM brickvault.intake_stations s WHERE workspace_id=$1 AND EXISTS (
                SELECT 1 FROM brickvault.intake_station_jobs j WHERE j.station_id=s.id AND j.receipt_id=$2)
            ORDER BY s.id FOR UPDATE
            """, ReadStation, ct, settings.WorkspaceId, receiptId);
        foreach (var station in stations) await Reconcile(conn, tx, station, correlation, ct);
        var jobs = await Rows(conn, tx, $"""
            SELECT {JobColumns} FROM brickvault.intake_station_jobs j
            WHERE receipt_id=$1 AND EXISTS (SELECT 1 FROM brickvault.intake_stations s WHERE s.id=j.station_id AND s.workspace_id=$2)
            ORDER BY created_at DESC,id LIMIT 100
            """, ReadJob, ct, receiptId, settings.WorkspaceId);
        await tx.CommitAsync(ct);
        return jobs;
    }

    private static async Task<StationJobView?> ReadJob(NpgsqlConnection conn, NpgsqlTransaction tx, Guid id, CancellationToken ct) =>
        (await Rows(conn, tx, $"SELECT {JobColumns} FROM brickvault.intake_station_jobs WHERE id=$1", ReadJob, ct, id)).SingleOrDefault();

    private static async Task<StationJobView> StationJob(NpgsqlConnection conn, NpgsqlTransaction tx, Guid stationId, Guid id,
        CancellationToken ct) => await ReadJob(conn, tx, id, ct) is { } job && job.StationId == stationId ? job : throw Missing();

    public async Task<StationJobView> GetJob(Guid stationId, Guid jobId, Guid correlation, CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        await Reconcile(conn, tx, station, correlation, ct);
        var job = await StationJob(conn, tx, stationId, jobId, ct);
        await tx.CommitAsync(ct);
        return job;
    }

    public async Task<StationJobView> Queue(Guid stationId, StationJobRequest request, Guid correlation, CancellationToken ct)
    {
        var hasLabelDetails = request.LabelNotes is not null || request.LabelPrice is not null || request.LabelCurrency is not null;
        if (request.CommandId == Guid.Empty || !Kind(request.Kind) || request.ReceiptId == Guid.Empty ||
            request.DraftId == Guid.Empty || request.ReplacesJobId == Guid.Empty || request.ReplacesJobId == request.CommandId ||
            request.TareJobId == Guid.Empty || (request.Kind != Sample && request.TareJobId is not null) ||
            (request.Kind == Label
                ? request.ReceiptId is null || request.DraftId is not null || request.Mode is not ("direct" or "queued") ||
                    (request.ReplacesJobId is not null && hasLabelDetails)
                : request.DraftId is null || request.ReceiptId is not null || request.ReplacesJobId is not null || request.Mode is not null || hasLabelDetails) ||
            (request.Mode == "direct" ? request.ConfirmedMedia != LabelMedia : request.ConfirmedMedia is not null))
            throw Invalid();
        var labelDetails = CheckLabelDetails(request.LabelNotes, request.LabelPrice, request.LabelCurrency);

        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        await Reconcile(conn, tx, station, correlation, ct);
        if (await ReadJob(conn, tx, request.CommandId, ct) is { } replay)
        {
            if (replay.StationId != stationId || replay.Kind != request.Kind || replay.DraftId != request.DraftId ||
                replay.ReceiptId != request.ReceiptId || replay.Mode != request.Mode || replay.ReplacesJobId != request.ReplacesJobId ||
                (request.TareJobId is Guid pinnedTare && replay.TareJobId != pinnedTare))
                throw CommandConflict();
            if (replay.Kind == Label && replay.ReplacesJobId is null &&
                labelDetails != await SavedLabelDetails(conn, tx, replay.Id, ct)) throw CommandConflict();
            await tx.CommitAsync(ct);
            return replay;
        }
        if (!SameEpoch(station) || station.RevokedAt is not null || station.PairedAt is null)
            throw Conflict("station_unavailable", "Select an active paired intake station.");
        if (request.Mode != "queued" && (View(station).State != "online" || !station.Capabilities.Contains(request.Kind)))
            throw Conflict("station_capability_offline", "The selected station must be online with that device available.");
        if (request.Kind == Label && request.Mode == "direct")
        {
            await using var busy = Query(conn, tx, """
                SELECT EXISTS (SELECT 1 FROM brickvault.intake_station_jobs WHERE station_id=$1 AND
                    (state='dispatched' OR (kind='minifig_label' AND state IN ('queued','uncertain'))))
                """, stationId);
            if (await busy.ExecuteScalarAsync(ct) is true)
                throw Conflict("station_busy", "Wait for the station’s pending work or explicitly queue the label.");
        }
        await using (var capacity = Query(conn, tx, """
            SELECT count(*) FROM brickvault.intake_station_jobs WHERE station_id=$1 AND state IN ('held','queued')
            """, stationId))
        {
            if (await capacity.ExecuteScalarAsync(ct) is long count && count >= 100)
                throw Conflict("station_queue_full", "Complete or reconcile existing work on the selected station.");
        }

        var sample = request.Kind == Sample
            ? new StationSamplePayload((await RequireCurrentTare(conn, tx, stationId, request.TareJobId, ct)).Id)
            : null;
        var payload = sample is not null ? JsonSerializer.Serialize(sample, Wire.Json) :
            request.ReceiptId is Guid receiptId
                ? JsonSerializer.Serialize(await LabelPayload(conn, tx, receiptId, stationId, request, labelDetails, ct), Wire.Json)
                : "{}";
        var job = (await Rows(conn, tx, $"""
            INSERT INTO brickvault.intake_station_jobs(id,station_id,kind,draft_id,receipt_id,mode,replaces_job_id,payload,state,queued_until,tare_job_id)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,CASE WHEN $6='queued' THEN 'held' ELSE 'queued' END,
                CASE WHEN $6='queued' THEN NULL ELSE clock_timestamp()+$9 END,$10)
            ON CONFLICT (id) DO NOTHING RETURNING {JobColumns}
            """, ReadJob, ct, request.CommandId, stationId, request.Kind, Nullable(NpgsqlDbType.Uuid, request.DraftId),
            Nullable(NpgsqlDbType.Uuid, request.ReceiptId), Nullable(NpgsqlDbType.Text, request.Mode),
            Nullable(NpgsqlDbType.Uuid, request.ReplacesJobId), Nullable(NpgsqlDbType.Jsonb, payload), QueueLife,
            Nullable(NpgsqlDbType.Uuid, sample?.TareJobId))).SingleOrDefault()
            ?? throw CommandConflict();
        await Event(conn, tx, stationId, job.Id, job.State, "operator", correlation, ct);
        await tx.CommitAsync(ct);
        return job;
    }

    private static Fault CommandConflict() => Conflict("station_command_reused", "That command identifier already belongs to different station work.");

    private static async Task<StationLabelDetails> SavedLabelDetails(NpgsqlConnection conn, NpgsqlTransaction tx,
        Guid jobId, CancellationToken ct) => (await Rows(conn, tx, """
            SELECT payload->>'notes',payload->>'price' FROM brickvault.intake_station_jobs WHERE id=$1
            """, row => new StationLabelDetails(TextOrNull(row, 0), TextOrNull(row, 1)), ct, jobId)).Single();

    private static async Task<(Guid Id, StationTareEvidence Evidence)> RequireCurrentTare(NpgsqlConnection conn, NpgsqlTransaction tx,
        Guid stationId, Guid? requestedTare, CancellationToken ct)
    {
        var tare = (await Rows(conn, tx, $"""
            SELECT id,evidence FROM ({LatestTare}) latest
            WHERE state='succeeded' AND completed_at > clock_timestamp()-$2 AND ($3 IS NULL OR id=$3)
                AND (evidence->>'sampledAt')::timestamptz > clock_timestamp()-$2
            """, row => (Id: row.GetGuid(0), Evidence: JsonSerializer.Deserialize<StationTareEvidence>(row.GetString(1), Wire.Json)),
            ct, stationId, ReceiptLife, Nullable(NpgsqlDbType.Uuid, requestedTare))).SingleOrDefault();
        if (tare.Evidence is null) throw TareMismatch();
        return (tare.Id, tare.Evidence);
    }

    private static Fault TareMismatch() => Conflict("station_tare_mismatch", "Tare the scale again on this station and capture a fresh sample.");

    public async Task<StationJobView> ChangeHeldLabel(Guid stationId, Guid jobId, StationReleaseRequest? release,
        Guid correlation, CancellationToken ct)
    {
        var releasing = release is not null;
        if (releasing && release!.ConfirmedMedia != LabelMedia) throw Invalid();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        await Reconcile(conn, tx, station, correlation, ct);
        var job = await StationJob(conn, tx, stationId, jobId, ct);
        if (job.Kind != Label || (releasing && job.Mode != "queued")) throw HeldLabelConflict();
        if ((releasing && job.ReleasedAt is not null) || (!releasing && job.State == "cancelled"))
        {
            await tx.CommitAsync(ct);
            return job;
        }
        if (releasing ? job.State != "held" : job.State is not ("held" or "queued")) throw HeldLabelConflict();
        if (releasing && (View(station).State != "online" || !station.Capabilities.Contains(Label)))
            throw Conflict("station_capability_offline", "Connect the selected station and make its label printer available before releasing held labels.");

        var changed = (await Rows(conn, tx, $"""
            UPDATE brickvault.intake_station_jobs SET state=CASE WHEN $2 THEN 'queued' ELSE 'cancelled' END,
                released_at=CASE WHEN $2 THEN clock_timestamp() ELSE released_at END,
                completed_at=CASE WHEN $2 THEN NULL ELSE clock_timestamp() END
            WHERE id=$1 RETURNING {JobColumns}
            """, ReadJob, ct, job.Id, releasing)).Single();
        await Event(conn, tx, stationId, job.Id, releasing ? "released" : "cancelled", "operator", correlation, ct);
        await tx.CommitAsync(ct);
        return changed;
    }

    private static Fault HeldLabelConflict() => Conflict("label_queue_state_changed",
        "Refresh the label queue. A claimed attempt requires physical review.");

    internal static async Task LockLabelReceipt(NpgsqlConnection conn, NpgsqlTransaction tx, Guid receiptId, CancellationToken ct)
    {
        // Serialize label attempts across stations for one saved delivery. No delivery row needs to change.
        await using var receiptLock = Query(conn, tx, "SELECT pg_advisory_xact_lock(471144,hashtext($1::text))", receiptId);
        await receiptLock.ExecuteNonQueryAsync(ct);
    }

    private static async Task<StationLabelPayload> LabelPayload(NpgsqlConnection conn, NpgsqlTransaction tx,
        Guid receiptId, Guid stationId, StationJobRequest request, StationLabelDetails details, CancellationToken ct)
    {
        await LockLabelReceipt(conn, tx, receiptId, ct);
        var replacesJobId = request.ReplacesJobId;
        var tail = (await Rows(conn, tx, """
            SELECT id,state,payload FROM brickvault.intake_station_jobs j WHERE receipt_id=$1
            AND NOT EXISTS (SELECT 1 FROM brickvault.intake_station_jobs successor WHERE successor.replaces_job_id=j.id)
            """, row => (Id: row.GetGuid(0), State: row.GetString(1), Payload: row.GetString(2)), ct, receiptId)).SingleOrDefault();
        if (tail.Id != Guid.Empty && (tail.Id != replacesJobId ||
            tail.State is not ("confirmed_printed" or "confirmed_not_printed" or "failed_before_effect" or "cancelled")))
            throw Conflict("label_recovery_required", "Use the existing label job and reconcile its outcome before authorizing another copy.");
        if (tail.Id == Guid.Empty && replacesJobId is not null) throw Missing();
        if (await IntakeReceiptEvidence.ActiveLabel(conn, tx, receiptId, ct) is { HasJob: false } saved)
        {
            if (saved.Assigned.JobId != request.CommandId || saved.Assigned.StationId != stationId ||
                saved.Assigned.Mode != request.Mode || saved.Assigned.ReplacesJobId != replacesJobId ||
                (replacesJobId is null && (details.Notes != saved.Snapshot.Notes || details.Price != saved.Snapshot.Price)))
                throw IntakeReceiptEvidence.LabelAssignmentChanged();
            return saved.Snapshot;
        }
        if (tail.Id != Guid.Empty)
            return JsonSerializer.Deserialize<StationLabelPayload>(tail.Payload!, Wire.Json) ?? throw new InvalidOperationException();

        return (await Rows(conn, tx, """
            SELECT d.id,c.item_number,c.name,c.condition,d.quantity
            FROM brickvault.deliveries d
            JOIN brickvault.commands journal ON journal.command_id=d.command_id AND journal.kind='delivery' AND journal.entity_id=d.id
            JOIN brickvault.catalog c ON c.id=d.catalog_id AND c.revision=d.catalog_revision AND c.item_type='minifigure'
            WHERE d.id=$1
            """, row => new StationLabelPayload(row.GetGuid(0), row.GetString(1), row.GetString(2), row.GetString(3), row.GetInt32(4),
                details.Notes, details.Price),
            ct, receiptId)).SingleOrDefault() ?? throw Conflict("label_receipt_ineligible",
            "Select a saved minifigure delivery with a recorded catalog identity.");
    }

    public async Task<StationDispatch?> Poll(string bearer, StationPollRequest request, Guid correlation, CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await AgentStation(conn, tx, bearer, ct);
        CheckVersion(request.ProtocolVersion, request.AgentVersion);
        if (request.Capabilities is not { Length: <= 4 } || !request.Capabilities.All(Kind) ||
            request.Capabilities.Distinct(StringComparer.Ordinal).Count() != request.Capabilities.Length) throw Invalid();
        await using (var mark = Query(conn, tx, """
            UPDATE brickvault.intake_stations SET last_seen_at=clock_timestamp(),agent_version=$2,capabilities=$3 WHERE id=$1
            """, station.Id, request.AgentVersion, request.Capabilities))
            await mark.ExecuteNonQueryAsync(ct);
        await Reconcile(conn, tx, station, correlation, ct);

        // Commit before exposing the dispatch token. A lost poll response remains fenced and is never reissued.
        var secret = NewSecret();
        var dispatch = (await Rows(conn, tx, """
            UPDATE brickvault.intake_station_jobs SET state='dispatched',dispatch_digest=$2,
                dispatched_at=statement_timestamp(),execute_before=statement_timestamp()+$3
            WHERE id=(SELECT id FROM brickvault.intake_station_jobs AS queued
                WHERE station_id=$1 AND state='queued' AND kind=ANY($4)
                  AND (queued_until IS NULL OR queued_until > statement_timestamp())
                  AND NOT EXISTS (SELECT 1 FROM brickvault.intake_station_jobs WHERE station_id=$1 AND state='dispatched')
                  AND (queued.kind<>'minifig_label' OR NOT EXISTS (SELECT 1 FROM brickvault.intake_station_jobs
                       WHERE station_id=$1 AND kind='minifig_label' AND state='uncertain'))
                ORDER BY created_at,id LIMIT 1)
            RETURNING id,kind,execute_before,payload
            """, row => new StationDispatch(row.GetGuid(0), row.GetString(1), secret, row.GetDateTime(2), JsonValue(row, 3)),
            ct, station.Id, Digest("dispatch", secret), ExecuteWindow, request.Capabilities)).SingleOrDefault();
        if (dispatch is not null) await Event(conn, tx, station.Id, dispatch.Id, "dispatched", "station", correlation, ct);
        await tx.CommitAsync(ct);
        return dispatch;
    }

    public async Task<StationJobView> Result(string bearer, Guid jobId, StationResultRequest request, string? scaleFailure,
        Guid correlation, CancellationToken ct)
    {
        if (!Token(request.DispatchToken)) throw Credential();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await AgentStation(conn, tx, bearer, ct);
        var job = await StationJob(conn, tx, station.Id, jobId, ct);
        var proof = (await Rows(conn, tx, """
            SELECT result_digest FROM brickvault.intake_station_jobs WHERE id=$1 AND dispatch_digest=$2
            """, row => (Accepted: row.IsDBNull(0) ? null : row.GetFieldValue<byte[]>(0), Exists: true), ct,
            job.Id, Digest("dispatch", request.DispatchToken))).SingleOrDefault();
        if (!proof.Exists) throw Credential();

        var evidence = ReadEvidence(job.Kind, request, scaleFailure);
        if (evidence is StationScaleEvidence sample && sample.TareJobId != job.TareJobId) throw TareMismatch();
        var encodedEvidence = evidence is null ? null : JsonSerializer.Serialize(evidence, evidence.GetType(), Wire.Json);
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes($"{request.Outcome}\n{encodedEvidence}"));
        if (proof.Accepted is not null)
        {
            if (!CryptographicOperations.FixedTimeEquals(digest, proof.Accepted)) throw Settled();
            await tx.CommitAsync(ct);
            return job;
        }
        if (job.State is not ("dispatched" or "uncertain")) throw Settled();

        var now = DateTime.UtcNow;
        var state = request.Outcome;
        if (evidence is not null && request.Outcome == "succeeded")
        {
            var observed = EvidenceTime(evidence);
            var invalidScaleTime = false;
            if (evidence is StationScaleEvidence measured)
            {
                var tareTime = await PreviousTareTime(conn, tx, station.Id, measured.TareJobId, ct);
                invalidScaleTime = observed <= tareTime || observed - tareTime > ReceiptLife;
            }
            if (observed.Offset != TimeSpan.Zero || observed.UtcDateTime < job.DispatchedAt!.Value - ClockTolerance ||
                observed.UtcDateTime > job.ExecuteBefore!.Value + ClockTolerance || observed.UtcDateTime > now + ClockTolerance ||
                invalidScaleTime || (job.Kind != Label && now > job.DispatchedAt.Value + SettleWindow))
            {
                state = "uncertain";
                encodedEvidence = null;
            }
            else if (job.Kind == Label) state = "submitted";
        }
        var settled = (await Rows(conn, tx, $"""
            UPDATE brickvault.intake_station_jobs SET state=$2,evidence=$3,result_digest=$4,completed_at=clock_timestamp()
            WHERE id=$1 RETURNING {JobColumns}
            """, ReadJob, ct, job.Id, state, Nullable(NpgsqlDbType.Jsonb, encodedEvidence), digest)).Single();
        await Event(conn, tx, station.Id, job.Id, state, "station", correlation, ct);
        await tx.CommitAsync(ct);
        return settled;
    }

    private static async Task<DateTimeOffset> PreviousTareTime(NpgsqlConnection conn, NpgsqlTransaction tx,
        Guid stationId, Guid tareJobId, CancellationToken ct)
    {
        var tare = await StationJob(conn, tx, stationId, tareJobId, ct);
        if (tare.State == "succeeded" && tare.Kind == Tare &&
            tare.Evidence?.Deserialize<StationTareEvidence>(Wire.Json) is { } evidence)
            return evidence.SampledAt;
        throw TareMismatch();
    }

    private static Fault Settled() => Conflict("station_result_conflict", "The station job already has a different recorded outcome.");

    public async Task<StationJobView> Review(Guid stationId, Guid jobId, StationReviewRequest request, Guid correlation, CancellationToken ct)
    {
        if (request.Outcome is not ("confirmed_printed" or "confirmed_not_printed") || !Text(request.Note, 240)) throw Invalid();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var station = await OwnerStation(conn, tx, stationId, ct);
        await Reconcile(conn, tx, station, correlation, ct);
        var job = await StationJob(conn, tx, stationId, jobId, ct);
        if (job.State == request.Outcome && job.ReviewNote == request.Note)
        {
            await tx.CommitAsync(ct);
            return job;
        }
        if (job.Kind != Label || job.State is not ("submitted" or "uncertain") ||
            (job.State == "uncertain" && job.ExecuteBefore is DateTime deadline && DateTime.UtcNow < deadline + HumanPrintReviewDelay))
            throw Conflict("label_review_unavailable", "Wait until the dispatch window closes and inspect the printer and its queue.");

        var reviewed = (await Rows(conn, tx, $"""
            UPDATE brickvault.intake_station_jobs SET state=$2,review_note=$3,completed_at=clock_timestamp()
            WHERE id=$1 RETURNING {JobColumns}
            """, ReadJob, ct, job.Id, request.Outcome, request.Note)).Single();
        await Event(conn, tx, stationId, job.Id, request.Outcome, "operator", correlation, ct);
        await tx.CommitAsync(ct);
        return reviewed;
    }

    internal async Task<(StationScaleEvidence Sample, StationTareEvidence Tare)> ReceiptScaleEvidence(NpgsqlConnection conn,
        NpgsqlTransaction tx, Guid workspaceId, Guid draftId, IntakeScaleConfirmation proof, CancellationToken ct)
    {
        var sample = await ReceiptEvidence<StationScaleEvidence>(conn, tx, workspaceId, proof.StationId,
            proof.SampleJobId, draftId, Sample, ct);
        if (sample.TareJobId != proof.TareJobId) throw IntakeReceiptEvidence.InvalidReading();
        // Reading the draft-bound sample locks the authenticated station. A concurrent tare must wait
        // until receipt attachment completes, then can invalidate the zero for subsequent receipts.
        var tare = await RequireCurrentTare(conn, tx, proof.StationId, proof.TareJobId, ct);
        return (sample, tare.Evidence);
    }

    public async Task<T> ReceiptEvidence<T>(NpgsqlConnection conn, NpgsqlTransaction tx, Guid workspaceId, Guid stationId,
        Guid jobId, Guid draftId, string kind, CancellationToken ct) where T : class
    {
        if (workspaceId != settings.WorkspaceId || stationId == Guid.Empty || jobId == Guid.Empty || draftId == Guid.Empty ||
            kind is not (Camera or Sample)) throw Invalid();
        var evidence = (await Rows(conn, tx, """
            SELECT j.evidence FROM brickvault.intake_station_jobs j JOIN brickvault.intake_stations s ON s.id=j.station_id
            WHERE s.id=$1 AND s.workspace_id=$2 AND s.epoch=$3 AND s.revoked_at IS NULL
              AND j.id=$4 AND j.draft_id=$5 AND j.kind=$6 AND j.state='succeeded' AND j.evidence IS NOT NULL
              AND j.completed_at > clock_timestamp()-$7 FOR SHARE OF s
            """, row => JsonSerializer.Deserialize<T>(row.GetString(0), Wire.Json), ct,
            stationId, workspaceId, epoch, jobId, draftId, kind, ReceiptLife)).SingleOrDefault();
        if (evidence is null || EvidenceTime(evidence).UtcDateTime <= DateTime.UtcNow - ReceiptLife)
            throw Conflict("station_evidence_unavailable", "Capture a fresh result for this draft on the selected station.");
        return evidence;
    }
}
