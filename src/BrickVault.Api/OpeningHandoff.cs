using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OpeningHandoffCommand
{
    public required Guid CommandId { get; init; }
    public required string OrderId { get; init; }
    public required int ExpectedOrderRevision { get; init; }
    public required int ExpectedVersion { get; init; }
    public required int ExpectedPackVersion { get; init; }
    public required Guid? ExpectedAddressReviewId { get; init; }
    public required Guid ParcelId { get; init; }
    public required Guid DocumentId { get; init; }
    public required string ConfirmedOrder { get; init; }
    public required string ParcelLabel { get; init; }
    public required string ToteCode { get; init; }
    public required string TrackingNumber { get; init; }
    public required int Quantity { get; init; }
    public required string Evidence { get; init; }
    public required bool HandoffConfirmed { get; init; }

    internal long Validate()
    {
        if (CommandId == Guid.Empty || ParcelId == Guid.Empty || DocumentId == Guid.Empty ||
            ExpectedAddressReviewId == Guid.Empty || ExpectedOrderRevision < 1 || ExpectedVersion is < 1 or int.MaxValue ||
            ExpectedPackVersion < 1 || !OrderRevisions.ParseOrderId(OrderId, out var remote) || ConfirmedOrder != OrderId ||
            !OpeningPickCommand.Label(ParcelLabel, 64) || !OpeningPickCommand.Label(ToteCode, 64) ||
            !OpeningPickCommand.Label(TrackingNumber, 150) || Quantity < 1 ||
            !OpeningPickCommand.Label(Evidence, 500) || !HandoffConfirmed)
            throw new Fault(400, "invalid_opening_handoff", "Confirm the order, parcel, tote, tracking, quantity and carrier receipt.");
        return remote;
    }
}

internal sealed record OpeningParcel(Guid Id, string Label, string ToteCode, int PackVersion, int Quantity,
    string ItemCostUsd, Guid? DocumentId, string? Carrier, string? TrackingNumber, Guid? HandoffId,
    DateTime? HandedOffAt, string? Evidence, int? HandoffVersion);

internal sealed partial class OpeningPicks
{
    internal static Task<List<OpeningParcel>> ParcelHistory(NpgsqlConnection c, NpgsqlTransaction tx,
        long remote, CancellationToken ct) => Rows(c, tx, """
            SELECT id,label,tote_code,pack_version,quantity,cost_minor,document_id,carrier,tracking_number,
                   handoff_id,handed_off_at,evidence,handoff_version
            FROM brickvault.opening_parcel_details WHERE remote_order=$1 ORDER BY label,id
            """, r => new OpeningParcel(r.GetGuid(0), r.GetString(1), r.GetString(2), r.GetInt32(3), r.GetInt32(4),
                Dollars(r.GetDecimal(5)), Optional<Guid>(r, 6), r.IsDBNull(7) ? null : r.GetString(7),
                r.IsDBNull(8) ? null : r.GetString(8), Optional<Guid>(r, 9), Optional<DateTime>(r, 10),
                r.IsDBNull(11) ? null : r.GetString(11), Optional<int>(r, 12)), ct, remote);

    internal Task<Receipt> Handoff(OpeningHandoffCommand cmd, Guid correlationId, CancellationToken ct)
    {
        const string kind = "fulfillment-opening-handoff";
        var remote = cmd.Validate();
        return SaveMovement(kind, cmd.CommandId, cmd.ExpectedVersion, LotOwnershipRules.Digest(kind, cmd),
            (c, tx, eventId) => Query(c, tx, """
                SELECT brickvault.post_opening_handoff($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                """, eventId, cmd.CommandId, remote, cmd.ExpectedOrderRevision, cmd.ExpectedVersion, cmd.ExpectedPackVersion,
                Nullable(NpgsqlDbType.Uuid, cmd.ExpectedAddressReviewId), cmd.ParcelId, cmd.DocumentId, cmd.ParcelLabel,
                cmd.ToteCode, cmd.TrackingNumber, cmd.Quantity, cmd.Evidence, cmd.HandoffConfirmed), correlationId, ct);
    }
}
