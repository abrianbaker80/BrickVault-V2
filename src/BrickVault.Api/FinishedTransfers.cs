using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedTransferCommand(Guid CommandId, Guid PositionId, int ExpectedRevision,
    Guid SourceLocationId, string ConfirmedSourceLocationCode, Guid DestinationLocationId,
    string ConfirmedDestinationLocationCode, string Reason,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] int ExpectedInspectionVersion = 0)
{
    private static bool TextFits(string? value, int max) => value is { Length: > 0 } &&
        value.Length <= max && value == value.Trim() && !value.Any(char.IsControl);

    public void Validate()
    {
        if (ExpectedInspectionVersion < 0 || CommandId == Guid.Empty || PositionId == Guid.Empty || ExpectedRevision is < 1 or int.MaxValue ||
            SourceLocationId == Guid.Empty || DestinationLocationId == Guid.Empty || SourceLocationId == DestinationLocationId ||
            !TextFits(ConfirmedSourceLocationCode, 48) || !TextFits(ConfirmedDestinationLocationCode, 48) ||
            !TextFits(Reason, 240)) throw Fault.Invalid();
    }
}

internal sealed record FinishedTransferRow(Guid CommandId, Guid CorrelationId, int Revision, Guid SourceLocationId,
    string SourceLocationCode, Guid DestinationLocationId, string DestinationLocationCode, string Reason, DateTime RecordedAt,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] int InspectionVersion,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDispositionEvidence? Disposition = null);

internal sealed record FinishedTransferHistory(Guid PositionId, Guid LocationId, int Revision, List<FinishedTransferRow> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? NextBefore,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] int InspectionVersion,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDispositionStatus? Disposition = null);

internal sealed class FinishedTransfers(NpgsqlDataSource db)
{
    private const string Kind = "finished-transfer";

    public async Task<Receipt> Save(FinishedTransferCommand command, Guid correlation, CancellationToken token, bool dispositionsSupported = true)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        if (!dispositionsSupported) await FinishedDispositions.RequireLegacyPosition(connection, tx, command.PositionId, token);

        // A finished item retains one identity across moves, independent of donor purchase revisions.
        var receipt = new Receipt(command.CommandId, command.PositionId, command.ExpectedRevision + 1, Kind, correlation);
        try
        {
            await using var move = Query(connection, tx, """
                INSERT INTO brickvault.project_output_transfers(command_id,position_id,revision,
                    source_location_id,source_location_code,destination_location_id,destination_location_code,reason,inspection_version)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """, command.CommandId, command.PositionId, receipt.Revision, command.SourceLocationId,
                command.ConfirmedSourceLocationCode, command.DestinationLocationId,
                command.ConfirmedDestinationLocationCode, command.Reason, command.ExpectedInspectionVersion);
            await move.ExecuteNonQueryAsync(token);
            // The guard holds the origin lock here, including after a concurrent disposition.
            if (!dispositionsSupported) await FinishedDispositions.RequireLegacyPosition(connection, tx, command.PositionId, token);
            await CommandJournal.Append(connection, tx, receipt, digest, "record-receiving", token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (Transfers.Rejection(ex) is { } fault) { throw fault; }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_transfer_label" or "finished_transfer_invalid")
        {
            throw new Fault(409, "transfer_bin_confirmation_mismatch", "Confirm both registered bin labels before moving the finished item.");
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_buyer_transfer")
        {
            throw new Fault(409, "finished_buyer_reserved", "This unit is reserved for a buyer. Review the order before moving it.");
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_transfer_review_required")
        {
            throw new Fault(409, "finished_review_required", "Inspect this finished item and resolve its open review before moving it.");
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_transfer_stale" or "finished_transfer_inspection_stale" or
            "finished_transfer_position_revision" or "commands_kind_entity_id_revision_key")
        {
            throw new Fault(409, "revision_conflict", "Check the current bin and transfer history before moving this finished item.");
        }
    }

    public async Task<FinishedTransferHistory> History(Guid positionId, int? before, CancellationToken token)
    {
        if (positionId == Guid.Empty || before is < 2) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var current = await Rows(connection, tx, """
            SELECT location_id,revision,inspection_version,disposition_state,disposition_revision,disposition_id,loss_id FROM brickvault.current_project_outputs WHERE command_id=$1
            """, r => (LocationId: r.GetGuid(0), Revision: r.GetInt32(1), InspectionVersion: r.GetInt32(2), Disposition: FinishedDispositionStatus.Read(r, 3)), token, positionId);
        if (current.Count == 0) throw new Fault(404, "unknown_finished_item", "This finished item could not be found.");
        var rows = await Rows(connection, tx, """
            WITH movements AS (
                SELECT command_id,revision,source_location_id,source_location_code,destination_location_id,destination_location_code,
                       reason,recorded_at,inspection_version,NULL::text AS action,NULL::uuid AS reference_id,NULL::text AS assessment,
                       NULL::smallint AS observed_contents,NULL::text AS state,NULL::uuid AS loss_id,
                       NULL::uuid AS reduced_offer_id,NULL::integer AS reduced_draft_version
                FROM brickvault.project_output_transfers WHERE position_id=$1
                UNION ALL
                SELECT command_id,revision,source_location_id,source_location_code,destination_location_id,destination_location_code,
                       reason,recorded_at,inspection_version,action,reference_id,assessment,observed_contents,state,loss_id,reduced_offer_id,reduced_draft_version
                FROM brickvault.project_output_dispositions WHERE position_id=$1
            )
            SELECT m.command_id,c.correlation_id,m.revision,m.source_location_id,m.source_location_code,m.destination_location_id,
                   m.destination_location_code,m.reason,m.recorded_at,m.inspection_version,
                   m.action,m.reference_id,m.assessment,m.observed_contents,m.state,m.loss_id,m.reduced_offer_id,m.reduced_draft_version
            FROM movements m JOIN brickvault.commands c USING(command_id)
            WHERE ($2::integer IS NULL OR m.revision<$2)
            ORDER BY m.revision DESC LIMIT 26
            """, r => new FinishedTransferRow(r.GetGuid(0), r.GetGuid(1), r.GetInt32(2), r.GetGuid(3), r.GetString(4),
                r.GetGuid(5), r.GetString(6), r.GetString(7), r.GetDateTime(8), r.GetInt32(9),
                r.IsDBNull(10) ? null : new FinishedDispositionEvidence(r.GetString(10), r.GetGuid(11), r.GetString(12),
                    SetContents.Read(r, 13), r.GetString(14), r.GetGuid(15), Optional<Guid>(r, 16), Optional<int>(r, 17))), token, positionId,
            Nullable(NpgsqlDbType.Integer, before));
        int? next = null;
        if (rows.Count > 25)
        {
            rows.RemoveAt(25);
            next = rows[^1].Revision;
        }
        return new(positionId, current[0].LocationId, current[0].Revision, rows, next, current[0].InspectionVersion, current[0].Disposition);
    }
}
