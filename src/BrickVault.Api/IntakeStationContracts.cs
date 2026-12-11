using System.Globalization;
using System.Text.Json;

namespace BrickVault.Api;

internal static class IntakeStationContract
{
    internal const int Protocol = 1;
    internal const string Camera = "camera_recognition";
    internal const string Tare = "scale_tare";
    internal const string Sample = "scale_sample";
    internal const string Label = "minifig_label";
    internal const string LabelMedia = "2.25x1.25-inch";

    internal static bool Kind(string? value) => value is Camera or Tare or Sample or Label;

    internal static bool Text(string? value, int max) => !string.IsNullOrWhiteSpace(value) &&
        value.Length <= max && value == value.Trim() && !value.Any(char.IsControl);

    internal static Fault Invalid() => new(400, "invalid_station_request", "Check the station request fields and allowed values.");
    internal static Fault Credential() => new(401, "station_credential_denied", "The station credential is invalid or unavailable.");
    internal static Fault Missing() => new(404, "station_target_missing", "The selected station or job is unavailable in this workspace.");
    internal static Fault Conflict(string code, string message) => new(409, code, message);

    internal static void CheckVersion(int protocol, string agent)
    {
        if (protocol != Protocol)
            throw new Fault(409, "station_protocol_unsupported", "Install an intake station agent for protocol version 1.");
        if (!Text(agent, 40)) throw Invalid();
    }

    internal static bool Token(string? value) => value is {Length: 43} &&
        value.All(ch => char.IsAsciiLetterOrDigit(ch) || ch is '-' or '_');

    internal static StationLabelDetails CheckLabelDetails(string? notes, decimal? price, string? currency)
    {
        if ((notes is not null && !Text(notes, 80)) || (price is null) != (currency is null)) throw Invalid();
        if (price is not decimal amount) return new StationLabelDetails(notes, null);
        if (amount is < 0 or > 1_000_000m || currency is not { Length: 3 } || !currency.All(ch => ch is >= 'A' and <= 'Z'))
            throw Invalid();
        var digits = OfferPriceScale.Digits(currency);
        if (decimal.Round(amount, digits) != amount) throw Invalid();
        return new StationLabelDetails(notes, $"{currency} {amount.ToString($"F{digits}", CultureInfo.InvariantCulture)}");
    }

    internal static object? ReadEvidence(string kind, StationResultRequest request, string? scaleFailure)
    {
        if (request.Outcome is not ("succeeded" or "failed_before_effect" or "uncertain")) throw Invalid();
        if (scaleFailure is not null)
        {
            if (request.Evidence is null && request.Outcome == "failed_before_effect" && (kind is Tare or Sample) &&
                scaleFailure is "no_reports" or "unusable_reports" or "unstable_readings")
                return new StationScaleFailureEvidence(scaleFailure);
            throw Invalid();
        }
        if (request.Outcome != "succeeded")
        {
            if (request.Evidence is not null) throw Invalid();
            return null;
        }
        if (request.Evidence is not { ValueKind: JsonValueKind.Object } evidence) throw Invalid();
        var timeField = kind switch { Camera => "capturedAt", Label => "submittedAt", _ => "sampledAt" };
        if (!evidence.TryGetProperty(timeField, out var time) || time.ValueKind != JsonValueKind.String ||
            time.GetString() is not { } timestamp || (!timestamp.EndsWith('Z') && !timestamp.EndsWith("+00:00", StringComparison.Ordinal)))
            throw Invalid();
        return kind switch
        {
            Camera when evidence.Deserialize<StationCameraEvidence>(Wire.Json) is { } camera &&
                camera.Candidates is { Length: <= 12 } && camera.Candidates.All(c => c is not null &&
                    c.ItemType is "part" or "minifig" or "set" && Text(c.ItemNumber, 64) && Text(c.Name, 160) &&
                    (c.ColorName is null || c.ItemType == "part" && Text(c.ColorName, 80)) &&
                    (c.Confidence is null or >= 0 and <= 1)) && (camera.Colors is null ||
                    camera.Colors is { Length: <= 5 } && camera.Colors.All(c => c is not null &&
                        Text(c.Name, 80) && c.Confidence is null or >= 0 and <= 1)) => camera,
            Tare when evidence.Deserialize<StationTareEvidence>(Wire.Json) is { } tare => tare,
            Sample when evidence.Deserialize<StationScaleEvidence>(Wire.Json) is { } scale &&
                scale.TareJobId != Guid.Empty && scale.Grams is >= -100000 and <= 100000 => scale,
            Label when evidence.Deserialize<StationLabelEvidence>(Wire.Json) is { } label && Text(label.SpoolJobId, 80) => label,
            _ => throw Invalid()
        };
    }

    internal static DateTimeOffset EvidenceTime(object evidence) => evidence switch
    {
        StationCameraEvidence camera => camera.CapturedAt,
        StationTareEvidence tare => tare.SampledAt,
        StationScaleEvidence sample => sample.SampledAt,
        StationLabelEvidence label => label.SubmittedAt,
        _ => throw new InvalidOperationException("Unrecognized station evidence.")
    };
}

internal sealed record StationCreateRequest { public required string Name { get; init; } }
internal sealed record StationPairRequest
{
    public required string PairingCode { get; init; }
    public required int ProtocolVersion { get; init; }
    public required string AgentVersion { get; init; }
}
internal sealed record StationPollRequest
{
    public required int ProtocolVersion { get; init; }
    public required string AgentVersion { get; init; }
    public required string[] Capabilities { get; init; }
}
internal sealed record StationJobRequest
{
    public required Guid CommandId { get; init; }
    public required string Kind { get; init; }
    public Guid? DraftId { get; init; }
    public Guid? TareJobId { get; init; }
    public Guid? ReceiptId { get; init; }
    public string? Mode { get; init; }
    public Guid? ReplacesJobId { get; init; }
    public string? ConfirmedMedia { get; init; }
    public string? LabelNotes { get; init; }
    public decimal? LabelPrice { get; init; }
    public string? LabelCurrency { get; init; }
}
internal sealed record StationResultRequest
{
    public required string DispatchToken { get; init; }
    public required string Outcome { get; init; }
    public JsonElement? Evidence { get; init; }
}
internal sealed record StationReviewRequest
{
    public required string Outcome { get; init; }
    public required string Note { get; init; }
}
internal sealed record StationReleaseRequest { public required string ConfirmedMedia { get; init; } }

internal sealed record StationView(Guid Id, string Name, string State, DateTime? LastSeenAt, string? AgentVersion,
    int? ProtocolVersion, string[] Capabilities);
internal sealed record StationEnrollment(StationView Station, string PairingCode, DateTime ExpiresAt);
internal sealed record StationPairing(Guid StationId, Guid WorkspaceId, string AgentToken, int ProtocolVersion);
internal sealed record StationDispatch(Guid Id, string Kind, string DispatchToken, DateTime ExecuteBefore, JsonElement Payload);
internal sealed record StationJobView(Guid Id, Guid StationId, string Kind, string State, Guid? DraftId, Guid? ReceiptId, string? Mode,
    Guid? ReplacesJobId, DateTime CreatedAt, DateTime? ReleasedAt, DateTime? DispatchedAt, DateTime? ExecuteBefore, DateTime? CompletedAt,
    JsonElement? Evidence, string? ReviewNote, Guid? TareJobId);
internal sealed record StationLabelPayload(Guid ReceiptId, string ItemNumber, string ItemName, string Condition, int Quantity,
    string? Notes = null, string? Price = null);
internal sealed record StationLabelDetails(string? Notes, string? Price);
internal sealed record StationSamplePayload(Guid TareJobId);
internal sealed record StationCameraCandidate
{
    public required string ItemType { get; init; }
    public required string ItemNumber { get; init; }
    public required string Name { get; init; }
    public string? ColorName { get; init; }
    public decimal? Confidence { get; init; }
}
internal sealed record StationCameraEvidence
{
    public required StationCameraCandidate[] Candidates { get; init; }
    public required DateTimeOffset CapturedAt { get; init; }
    public StationCameraColor[]? Colors { get; init; }
}
internal sealed record StationCameraColor
{
    public required string Name { get; init; }
    public decimal? Confidence { get; init; }
}
internal sealed record StationTareEvidence { public required DateTimeOffset SampledAt { get; init; } }
internal sealed record StationScaleFailureEvidence(string Reason);
internal sealed record StationScaleEvidence
{
    public required Guid TareJobId { get; init; }
    public required DateTimeOffset SampledAt { get; init; }
    public required decimal Grams { get; init; }
    public required bool Stable { get; init; }
}
internal sealed record StationLabelEvidence
{
    public required string SpoolJobId { get; init; }
    public required DateTimeOffset SubmittedAt { get; init; }
}
