using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectOpeningReservationCommand(
    [property: JsonRequired] Guid CommandId, [property: JsonRequired] Guid HoldId,
    [property: JsonRequired] int ExpectedRevision, [property: JsonRequired] string Action,
    [property: JsonRequired] Guid ProjectId, [property: JsonRequired] int ProjectRevision,
    [property: JsonRequired] Guid CatalogId, [property: JsonRequired] int CatalogRevision,
    [property: JsonRequired] Guid RunId, [property: JsonRequired] Guid PositionId,
    [property: JsonRequired] Guid LocationId, [property: JsonRequired] string InventoryId,
    [property: JsonRequired] int Quantity, [property: JsonRequired] string ConfirmedBinCode,
    [property: JsonRequired] string Reason,
    [property: JsonRequired, JsonIgnore(Condition = JsonIgnoreCondition.Never)] string? ReviewToken)
{
    internal void Validate()
    {
        if (CommandId == Guid.Empty || HoldId == Guid.Empty || ExpectedRevision is < 0 or int.MaxValue ||
            ProjectId == Guid.Empty || ProjectRevision <= 0 || CatalogId == Guid.Empty || CatalogRevision <= 0 ||
            RunId == Guid.Empty || PositionId == Guid.Empty || LocationId == Guid.Empty ||
            InventoryId is not { Length: >= 1 and <= 19 } || InventoryId[0] == '0' || !InventoryId.All(char.IsAsciiDigit) ||
            Quantity is < 1 or > 1_000_000 || !OpeningPickCommand.Label(ConfirmedBinCode, 48) ||
            !OpeningPickCommand.Label(Reason, 200)) throw Fault.Invalid();
        if (Action == "hold")
        {
            if (CommandId != HoldId || ExpectedRevision != 0 || ReviewToken is not { Length: 64 } ||
                !ReviewToken.All(char.IsAsciiHexDigitLower)) throw Fault.Invalid();
        }
        else if (Action != "release" || CommandId == HoldId || ExpectedRevision == 0 || ReviewToken is not null)
            throw Fault.Invalid();
    }
}

internal sealed record ProjectOpeningReservationEvidence(ProjectOpeningReservationCommand Command, Receipt Receipt, DateTime RecordedAt);
internal sealed record ProjectOpeningReservationProof(string ReviewToken, DateTime ExpiresAt);
internal sealed record ProjectOpeningReservation(Guid HoldId, int Revision, int ProjectRevision, Guid RunId, Guid PositionId,
    Guid LocationId, string BinCode, string InventoryId, int RemainingQuantity, bool Credited);

internal sealed partial class BuildProjects
{
    private const string OpeningReservationKind = "project-opening-reservation";

    private static async Task<ILookup<(Guid, Guid, int), ProjectOpeningReservation>> OpeningReservations(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid[] ids, CancellationToken token)
    {
        var active = await Rows(connection, tx, """
            SELECT h.project_id,h.catalog_id,h.catalog_revision,h.hold_id,h.revision,h.project_revision,h.run_id,
                   h.position_id,h.location_id,l.code,h.listing,h.remaining_quantity::integer,h.credited
            FROM brickvault.current_project_opening_reservations h JOIN brickvault.locations l ON l.id=h.location_id
            WHERE h.catalog_id=ANY($1) ORDER BY l.code,h.position_id,h.hold_id
            """, r => (Key: (r.GetGuid(0), r.GetGuid(1), r.GetInt32(2)), Hold: new ProjectOpeningReservation(
                r.GetGuid(3), r.GetInt32(4), r.GetInt32(5), r.GetGuid(6), r.GetGuid(7), r.GetGuid(8),
                r.GetString(9), r.GetString(10), r.GetInt32(11), r.GetBoolean(12))), token, ids);
        return active.ToLookup(row => row.Key, row => row.Hold);
    }

    public async Task<Receipt> SaveOpeningReservation(ProjectOpeningReservationCommand command, Guid correlationId, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(OpeningReservationKind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        // Serialize with admission, order scans, order reads, customer claims and inventory sweeps.
        // The database repeats these guards and re-evaluates the proof at insertion time.
        foreach (var sql in new[] { "SELECT pg_advisory_xact_lock_shared(471139,145)",
            "SELECT pg_advisory_xact_lock(471139,64)", "SELECT pg_advisory_xact_lock(471139,65)",
            "SELECT pg_advisory_xact_lock(471139,66)", "SELECT pg_advisory_xact_lock(471139,63)" })
        {
            await using var guard = Query(connection, tx, sql);
            await guard.ExecuteNonQueryAsync(token);
        }
        // Buyer releases acquire the order and allocation locks before the project lock.
        await LockProject(connection, tx, command.ProjectId, token);
        var receipt = new Receipt(command.CommandId, command.HoldId, command.ExpectedRevision + 1, OpeningReservationKind, correlationId);
        try
        {
            FinancialOpeningPosition? selected = null;
            await foreach (var row in OpeningValuation.Read(connection, tx, token, positionId: command.PositionId))
            {
                if (selected is not null || row.CatalogId != command.CatalogId || row.CatalogRevision != command.CatalogRevision ||
                    row.Position.RunId != command.RunId || row.Position.LocationId != command.LocationId ||
                    row.Position.InventoryId != command.InventoryId || row.Position.CountShortageOpen)
                    throw ReservationConflict();
                selected = row.Position;
            }
            if (selected is null) throw ReservationConflict();
            if (command.Action == "hold")
            {
                var flags = await OpeningReviewFlags(connection, tx, [selected], token);
                if (selected.UnclaimedQuantity < command.Quantity || flags.DemandListings.Contains(selected.InventoryId) ||
                    flags.ArchivedBins.Contains(selected.LocationId)) throw ReservationConflict();
            }
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.project_opening_reservations(command_id,hold_id,revision,action,project_id,
                    project_revision,catalog_id,catalog_revision,run_id,position_id,location_id,listing,
                    quantity,confirmed_bin_code,reason,review_token)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
                """, command.CommandId, command.HoldId, receipt.Revision, command.Action, command.ProjectId,
                command.ProjectRevision, command.CatalogId, command.CatalogRevision, command.RunId, command.PositionId,
                command.LocationId, command.InventoryId, command.Quantity, command.ConfirmedBinCode, command.Reason,
                Nullable(NpgsqlDbType.Text, command.ReviewToken));
            await insert.ExecuteNonQueryAsync(token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName is "project_hold_limit" or "commands_kind_entity_id_revision_key" ||
            e.ConstraintName?.StartsWith("project_reservation_", StringComparison.Ordinal) == true ||
            e.ConstraintName?.StartsWith("project_opening_", StringComparison.Ordinal) == true)
        {
            throw e.ConstraintName switch
            {
                "project_reservation_confirmation" or "project_opening_confirmation" => new Fault(409, "project_opening_confirmation", "Confirm the exact bin label."),
                "project_hold_limit" => new Fault(409, "project_hold_limit", "This hold would exceed the project requirement."),
                _ => ReservationConflict()
            };
        }
    }

    private static Fault ReservationConflict() => new(409, "project_opening_stale",
        "Refresh the project and check the bin count, customer orders and listing before trying again.");

    public async Task<ProjectOpeningReservationEvidence> OpeningReservation(Guid projectId, Guid commandId, CancellationToken token)
    {
        if (projectId == Guid.Empty || commandId == Guid.Empty) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var evidence = await Rows(connection, tx, """
            SELECT e.hold_id,e.revision,e.action,e.project_revision,e.catalog_id,e.catalog_revision,e.run_id,e.position_id,
                   e.location_id,e.listing,e.quantity,e.confirmed_bin_code,e.reason,e.review_token,e.recorded_at,c.correlation_id
            FROM brickvault.project_opening_reservations e JOIN brickvault.commands c USING(command_id)
            WHERE e.project_id=$1 AND e.command_id=$2 AND c.kind='project-opening-reservation'
              AND (c.entity_id,c.revision)=(e.hold_id,e.revision)
            """, r => new ProjectOpeningReservationEvidence(
                new(commandId, r.GetGuid(0), r.GetInt32(1)-1, r.GetString(2), projectId, r.GetInt32(3),
                    r.GetGuid(4), r.GetInt32(5), r.GetGuid(6), r.GetGuid(7), r.GetGuid(8), r.GetString(9),
                    r.GetInt32(10), r.GetString(11), r.GetString(12), r.IsDBNull(13) ? null : r.GetString(13)),
                new(commandId, r.GetGuid(0), r.GetInt32(1), OpeningReservationKind, r.GetGuid(15)), r.GetDateTime(14)),
            token, projectId, commandId);
        await tx.CommitAsync(token);
        return evidence.SingleOrDefault() ?? throw new Fault(404, "unknown_project_opening_reservation",
            "This project has no opening stock reservation decision for that command.");
    }
}
