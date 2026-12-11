using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record IntakeCameraConfirmation(Guid StationId, Guid JobId, int CandidateIndex)
{
    internal bool Valid => StationId != Guid.Empty && JobId != Guid.Empty && CandidateIndex >= 0;
}

internal sealed record IntakeScaleConfirmation(Guid StationId, Guid TareJobId, Guid SampleJobId, Guid WeightId)
{
    internal bool Valid => StationId != Guid.Empty && TareJobId != Guid.Empty && SampleJobId != Guid.Empty &&
        TareJobId != SampleJobId && WeightId != Guid.Empty;
}

internal sealed record IntakeLabelIntent(Guid CatalogId, int CatalogRevision, Guid StationId, string Mode, string? ConfirmedMedia, string? LabelNotes,
    decimal? LabelPrice, string? LabelCurrency)
{
    internal bool Valid => CatalogId != Guid.Empty && CatalogRevision > 0 && StationId != Guid.Empty && Mode is "direct" or "queued" &&
        (Mode == "direct" ? ConfirmedMedia == IntakeStationContract.LabelMedia : ConfirmedMedia is null) &&
        (LabelNotes is null || IntakeStationContract.Text(LabelNotes, 80)) &&
        ((LabelPrice is null && LabelCurrency is null) || (LabelPrice is >= 0 and <= 1_000_000 &&
            decimal.Round(LabelPrice.Value, 4) == LabelPrice && LabelCurrency is { Length: 3 } &&
            LabelCurrency.All(ch => ch is >= 'A' and <= 'Z')));
}

internal sealed record IntakeLabelResume(string? ConfirmedMedia);
internal sealed record IntakeLabelReassignment(Guid ExpectedJobId, Guid StationId, bool ConfirmedNoSubmission);

internal sealed record IntakeDeliveryConfirmation(Guid DraftId, Guid CatalogId, int CatalogRevision,
    IntakeCameraConfirmation? Camera, IntakeScaleConfirmation? Scale)
{
    internal bool Valid => DraftId != Guid.Empty && CatalogId != Guid.Empty && CatalogRevision > 0 && (Camera is not null || Scale is not null) &&
        Camera?.Valid != false && Scale?.Valid != false;
}

internal sealed record IntakeWeightCommand : ReceivingCommand
{
    [JsonIgnore]
    public override string Kind => "intake-unit-weight";

    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    public required decimal GramsPerPiece { get; init; }
    public required string Source { get; init; }

    protected override bool Valid() => CatalogId != Guid.Empty && CatalogRevision > 0 && ExpectedRevision >= 0 &&
        GramsPerPiece is > 0 and < 1_000_000 && decimal.Round(GramsPerPiece, 6) == GramsPerPiece && Text(Source, 160);
}

internal sealed record IntakeUnitWeight(Guid Id, Guid CatalogId, int CatalogRevision, int Version,
    decimal GramsPerPiece, string Source, DateTime RecordedAt);
internal sealed record IntakeWeightReadback(Guid CatalogId, int CatalogRevision, IntakeUnitWeight? Weight);
internal sealed record IntakeCameraReadback(Guid StationId, Guid JobId, DateTimeOffset CapturedAt,
    string ItemType, string ItemNumber, string Name, string? ColorName, string[] SuggestedColors, int? ConfirmedColorId);
internal sealed record IntakeScaleReadback(Guid StationId, Guid TareJobId, Guid SampleJobId, DateTimeOffset TaredAt,
    DateTimeOffset SampledAt, decimal NetGrams, IntakeUnitWeight UnitWeight, int ConfirmedQuantity);
internal sealed record IntakeLabelReadback(Guid JobId, Guid StationId, Guid? ReplacesJobId, string Mode,
    string? LabelNotes, decimal? LabelPrice, string? LabelCurrency);
internal sealed record IntakeStoredLabel(int Revision, IntakeLabelReadback Assigned, StationLabelPayload Snapshot, bool HasJob);
internal sealed record IntakeReceiptReadback(Guid DeliveryId, IntakeCameraReadback? Camera, IntakeScaleReadback? Scale, IntakeLabelReadback? LabelIntent);

internal sealed class IntakeReceiptEvidence(NpgsqlDataSource db)
{
    private static Fault Changed() => new(409, "intake_identity_changed",
        "The catalog identity has changed. Confirm the current variant before using station evidence.");
    private static Fault InvalidReading() => new(409, "intake_evidence_mismatch",
        "Review the station reading, selected item and confirmed quantity before receiving.");
    private static Fault WeightChanged() => new(409, "intake_weight_stale",
        "Reload the reference weight for this item before counting or recording another weight.");

    public async Task<IntakeWeightReadback> ReadWeight(Guid catalogId, CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        await using var command = Query(conn, tx, "SELECT revision FROM brickvault.catalog WHERE id=$1 FOR SHARE", catalogId);
        if (await command.ExecuteScalarAsync(ct) is not int revision) throw Changed();
        return new(catalogId, revision, await Weight(conn, tx, catalogId, revision, ct));
    }

    public async Task<Receipt> SaveWeight(IntakeWeightCommand input, Guid correlation, CancellationToken ct)
    {
        input.Validate();
        var digest = input.Digest();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        if (await CommandJournal.Replay(conn, tx, input.CommandId, digest, ct) is { } replay) return replay;
        await using var item = Query(conn, tx, """
            SELECT revision FROM brickvault.catalog WHERE id=$1 AND integration_eligible FOR UPDATE
            """, input.CatalogId);
        if (await item.ExecuteScalarAsync(ct) is not int revision || revision != input.CatalogRevision) throw Changed();
        var previous = await Weight(conn, tx, input.CatalogId, revision, ct);
        if ((previous?.Version ?? 0) != input.ExpectedRevision) throw WeightChanged();
        var id = Guid.NewGuid();
        var version = input.ExpectedRevision + 1;
        await using var insert = Query(conn, tx, """
            INSERT INTO brickvault.intake_unit_weights(id,command_id,catalog_id,catalog_revision,version,grams_per_piece,source)
            VALUES($1,$2,$3,$4,$5,$6,$7)
            """, id, input.CommandId, input.CatalogId, revision, version, decimal.Round(input.GramsPerPiece, 6), input.Source);
        await insert.ExecuteNonQueryAsync(ct);
        var receipt = new Receipt(input.CommandId, id, version, input.Kind, correlation);
        await CommandJournal.Append(conn, tx, receipt, digest, null, ct);
        await tx.CommitAsync(ct);
        return receipt;
    }

    private static async Task<IntakeUnitWeight?> Weight(NpgsqlConnection conn, NpgsqlTransaction tx, Guid catalogId,
        int revision, CancellationToken ct) => (await Rows(conn, tx, """
            SELECT id,version,grams_per_piece,source,recorded_at FROM brickvault.intake_unit_weights
            WHERE catalog_id=$1 AND catalog_revision=$2 ORDER BY version DESC LIMIT 1
            """, row => new IntakeUnitWeight(row.GetGuid(0), catalogId, revision, row.GetInt32(1), row.GetDecimal(2),
                row.GetString(3), row.GetDateTime(4)), ct, catalogId, revision)).SingleOrDefault();

    public async Task<IntakeReceiptReadback> ReadReceipt(Guid deliveryId, CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var result = await Rows(conn, tx, """
            SELECT i.camera::text,i.scale::text
            FROM brickvault.deliveries d LEFT JOIN brickvault.intake_receipt_evidence i ON i.delivery_id=d.id
            WHERE d.id=$1
            """, row => (Camera: row.IsDBNull(0) ? null : JsonSerializer.Deserialize<IntakeCameraReadback>(row.GetString(0), Wire.Json),
                Scale: row.IsDBNull(1) ? null : JsonSerializer.Deserialize<IntakeScaleReadback>(row.GetString(1), Wire.Json)), ct, deliveryId);
        if (result.Count == 0) throw new Fault(404, "unknown_delivery", "The delivery is unavailable in this workspace.");
        var trace = result.Single();
        var label = await ActiveLabel(conn, tx, deliveryId, ct);
        return new(deliveryId, trace.Camera, trace.Scale, label?.Assigned);
    }

    internal static async Task<IntakeStoredLabel?> ActiveLabel(NpgsqlConnection conn, NpgsqlTransaction tx, Guid deliveryId, CancellationToken ct) =>
        (await Rows(conn, tx, """
            SELECT l.revision,l.job_id,l.station_id,l.replaces_job_id,l.mode,l.label_notes,l.label_price,l.label_currency,l.snapshot::text,
                EXISTS(SELECT FROM brickvault.intake_station_jobs j WHERE j.id=l.job_id)
            FROM brickvault.intake_receipt_label_intents l WHERE l.delivery_id=$1 ORDER BY l.revision DESC LIMIT 1
            """, row => new IntakeStoredLabel(row.GetInt32(0), new(row.GetGuid(1), row.GetGuid(2), Optional<Guid>(row, 3), row.GetString(4),
                row.IsDBNull(5) ? null : row.GetString(5), Optional<decimal>(row, 6), row.IsDBNull(7) ? null : row.GetString(7)),
                JsonSerializer.Deserialize<StationLabelPayload>(row.GetString(8), Wire.Json) ?? throw new InvalidOperationException(), row.GetBoolean(9)),
            ct, deliveryId)).SingleOrDefault();

    internal static async Task SaveIntent(NpgsqlConnection conn, NpgsqlTransaction tx, Guid deliveryId,
        Guid workspaceId, IntakeLabelIntent label, CancellationToken ct)
    {
        var details = IntakeStationContract.CheckLabelDetails(label.LabelNotes, label.LabelPrice, label.LabelCurrency);
        var payload = (await Rows(conn, tx, """
            SELECT c.item_number,c.name,c.condition,d.quantity FROM brickvault.deliveries d JOIN brickvault.catalog c
              ON c.id=d.catalog_id AND c.revision=d.catalog_revision
            WHERE d.id=$1 AND c.id=$2 AND c.revision=$3 AND c.item_type='minifigure' FOR SHARE OF c
            """, row => new StationLabelPayload(deliveryId, row.GetString(0), row.GetString(1), row.GetString(2), row.GetInt32(3),
                details.Notes, details.Price), ct, deliveryId, label.CatalogId, label.CatalogRevision)).SingleOrDefault()
            ?? throw new Fault(409, "intake_label_not_minifigure", "Confirm a current minifigure catalog identity before saving a label request.");
        await using var selected = Query(conn, tx, """
            SELECT EXISTS(SELECT 1 FROM brickvault.intake_stations WHERE id=$1 AND workspace_id=$2)
            """, label.StationId, workspaceId);
        if (await selected.ExecuteScalarAsync(ct) is not true)
            throw new Fault(409, "intake_label_station_missing", "Choose a label station in this workspace before saving the label request.");
        await AddLabel(conn, tx, deliveryId, 1, new(Guid.NewGuid(), label.StationId, null, label.Mode,
            label.LabelNotes, label.LabelPrice, label.LabelCurrency), payload, ct);
    }

    private static async Task AddLabel(NpgsqlConnection conn, NpgsqlTransaction tx, Guid deliveryId, int revision,
        IntakeLabelReadback saved, StationLabelPayload payload, CancellationToken ct)
    {
        await using var add = Query(conn, tx, """
            INSERT INTO brickvault.intake_receipt_label_intents(delivery_id,revision,job_id,station_id,replaces_job_id,
                mode,label_notes,label_price,label_currency,snapshot) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
            """, deliveryId, revision, saved.JobId, saved.StationId, Nullable(NpgsqlDbType.Uuid, saved.ReplacesJobId), saved.Mode,
            Nullable(NpgsqlDbType.Text, saved.LabelNotes), Nullable(NpgsqlDbType.Numeric, saved.LabelPrice is decimal price ? decimal.Round(price, 4) : null),
            Nullable(NpgsqlDbType.Varchar, saved.LabelCurrency), Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(payload, Wire.Json)));
        await add.ExecuteNonQueryAsync(ct);
    }

    public async Task<StationJobView> ResumeLabel(IntakeStations stations, Guid deliveryId, IntakeLabelResume request,
        Guid correlation, CancellationToken ct)
    {
        var saved = (await ReadReceipt(deliveryId, ct)).LabelIntent ??
            throw new Fault(404, "intake_label_intent_missing", "This delivery has no saved label request.");
        return await stations.Queue(saved.StationId, new StationJobRequest
        {
            CommandId = saved.JobId, Kind = IntakeStationContract.Label, ReceiptId = deliveryId, Mode = saved.Mode,
            ReplacesJobId = saved.ReplacesJobId, ConfirmedMedia = request.ConfirmedMedia,
            LabelNotes = saved.ReplacesJobId is null ? saved.LabelNotes : null,
            LabelPrice = saved.ReplacesJobId is null ? saved.LabelPrice : null,
            LabelCurrency = saved.ReplacesJobId is null ? saved.LabelCurrency : null
        }, correlation, ct);
    }

    public async Task<IntakeLabelReadback> ReassignLabel(IntakeStations stations, Guid deliveryId, IntakeLabelReassignment request, CancellationToken ct)
    {
        if (request.ExpectedJobId == Guid.Empty || request.StationId == Guid.Empty || !request.ConfirmedNoSubmission)
            throw IntakeStationContract.Invalid();
        var directory = await stations.List(ct);
        if (!directory.Any(station => station.Id == request.StationId && station.State == "online" &&
            station.Capabilities.Contains(IntakeStationContract.Label)))
            throw new Fault(409, "station_capability_offline", "Choose an online station with the label printer available.");
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        await IntakeStations.LockLabelReceipt(conn, tx, deliveryId, ct);
        var current = await ActiveLabel(conn, tx, deliveryId, ct);
        if (current is null || current.Assigned.JobId != request.ExpectedJobId || current.Assigned.StationId == request.StationId)
            throw LabelAssignmentChanged();
        await using var prior = Query(conn, tx, """
            SELECT state FROM brickvault.intake_station_jobs WHERE id=$1 AND NOT EXISTS (
                SELECT FROM brickvault.intake_station_jobs WHERE replaces_job_id=$1)
            """, request.ExpectedJobId);
        var state = await prior.ExecuteScalarAsync(ct) as string;
        if (state != "cancelled" && (current.HasJob || directory.Any(station => station.Id == current.Assigned.StationId && station.State == "online")))
            throw LabelAssignmentChanged();
        var next = current.Assigned with { JobId = Guid.NewGuid(), StationId = request.StationId,
            ReplacesJobId = state == "cancelled" ? current.Assigned.JobId : current.Assigned.ReplacesJobId };
        await AddLabel(conn, tx, deliveryId, current.Revision + 1, next, current.Snapshot, ct);
        await tx.CommitAsync(ct);
        return next;
    }

    internal static Fault LabelAssignmentChanged() => new(409, "intake_label_assignment_changed",
        "Read the saved label request and reconcile any submitted copy before selecting another station.");

    internal static async Task Attach(NpgsqlConnection conn, NpgsqlTransaction tx, IntakeStations intakeStations,
        Guid workspaceId, Guid deliveryId, DeliveryCommand delivery, IntakeDeliveryConfirmation proof, CancellationToken ct)
    {
        var selected = (await Rows(conn, tx, """
            SELECT c.id,c.item_type,c.item_number,c.color_id FROM brickvault.deliveries d JOIN brickvault.catalog c ON c.id=d.catalog_id
            WHERE d.id=$1 AND d.catalog_revision=$2 AND c.revision=$2 AND c.integration_eligible FOR SHARE OF c
            """, row => (Id: row.GetGuid(0), Type: row.GetString(1), Number: row.GetString(2), Color: Optional<int>(row, 3)),
            ct, deliveryId, proof.CatalogRevision)).SingleOrDefault();
        if (selected.Id == Guid.Empty) throw Changed();

        IntakeCameraReadback? camera = null;
        if (proof.Camera is { } capture)
        {
            var reading = await intakeStations.ReceiptEvidence<StationCameraEvidence>(conn, tx, workspaceId, capture.StationId,
                capture.JobId, proof.DraftId, IntakeStationContract.Camera, ct);
            if (capture.CandidateIndex >= reading.Candidates.Length) throw InvalidReading();
            var candidate = reading.Candidates[capture.CandidateIndex];
            var candidateType = candidate.ItemType == "minifig" ? "minifigure" : candidate.ItemType;
            if (candidateType != selected.Type || !StringComparer.OrdinalIgnoreCase.Equals(candidate.ItemNumber, selected.Number))
                throw InvalidReading();
            camera = new(capture.StationId, capture.JobId, reading.CapturedAt, candidate.ItemType, candidate.ItemNumber,
                candidate.Name, candidate.ColorName, reading.Colors?.Select(color => color.Name).ToArray() ?? [], selected.Color);
        }

        IntakeScaleReadback? scale = null;
        if (proof.Scale is { } count)
        {
            var weight = await Weight(conn, tx, selected.Id, proof.CatalogRevision, ct);
            if (weight is null || weight.Id != count.WeightId) throw WeightChanged();
            var tare = await intakeStations.ReceiptEvidence<StationTareEvidence>(conn, tx, workspaceId, count.StationId,
                count.TareJobId, proof.DraftId, IntakeStationContract.Tare, ct);
            var sample = await intakeStations.ReceiptEvidence<StationScaleEvidence>(conn, tx, workspaceId, count.StationId,
                count.SampleJobId, proof.DraftId, IntakeStationContract.Sample, ct);
            if (!sample.Stable || sample.TareJobId != count.TareJobId || sample.SampledAt <= tare.SampledAt || sample.Grams <= 0 ||
                sample.Grams > weight.GramsPerPiece * 1_000_001 ||
                decimal.Round(sample.Grams / weight.GramsPerPiece, 0, MidpointRounding.AwayFromZero) != delivery.Quantity)
                throw InvalidReading();
            scale = new(count.StationId, count.TareJobId, count.SampleJobId, tare.SampledAt, sample.SampledAt,
                sample.Grams, weight, delivery.Quantity);
        }

        await using var save = Query(conn, tx, """
            INSERT INTO brickvault.intake_receipt_evidence(delivery_id,draft_id,camera_job_id,tare_job_id,sample_job_id,weight_id,camera,scale)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING
            """, deliveryId, proof.DraftId, Nullable(NpgsqlDbType.Uuid, camera?.JobId), Nullable(NpgsqlDbType.Uuid, scale?.TareJobId),
            Nullable(NpgsqlDbType.Uuid, scale?.SampleJobId), Nullable(NpgsqlDbType.Uuid, scale?.UnitWeight.Id),
            Nullable(NpgsqlDbType.Jsonb, camera is null ? null : JsonSerializer.Serialize(camera, Wire.Json)),
            Nullable(NpgsqlDbType.Jsonb, scale is null ? null : JsonSerializer.Serialize(scale, Wire.Json)));
        if (await save.ExecuteNonQueryAsync(ct) != 1)
            throw new Fault(409, "intake_evidence_used", "This receiving draft or station reading is already attached to a delivery.");
    }
}
