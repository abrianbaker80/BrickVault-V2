using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedDispositionCommand(Guid CommandId, Guid PositionId, int ExpectedRevision,
    [property: JsonRequired] int ExpectedInspectionVersion, string Action, Guid ReferenceId, Guid SourceLocationId,
    string ConfirmedSourceLocationCode, Guid DestinationLocationId, string ConfirmedDestinationLocationCode,
    string Assessment, string Reason, [property: JsonRequired] bool Confirmed,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? ObservedContents = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? ReducedOfferId = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? ReducedDraftVersion = null)
{
    private static bool ValidText(string? text, int max) => text is { Length: > 0 } && text.Length <= max &&
        text == text.Trim() && !text.Any(char.IsControl);

    internal void Validate()
    {
        var validAssessment = Action switch
        {
            "loss" => Assessment == "missing",
            "recover" => Assessment is "match" or "damaged" or "uncertain",
            "release" => Assessment == "match",
            _ => false
        };
        if (!Confirmed || !validAssessment || CommandId == Guid.Empty || PositionId == Guid.Empty || ReferenceId == Guid.Empty ||
            SourceLocationId == Guid.Empty || DestinationLocationId == Guid.Empty || ExpectedRevision is < 1 or int.MaxValue ||
            ExpectedInspectionVersion < 0 || !ValidText(ConfirmedSourceLocationCode, 48) || !ValidText(ConfirmedDestinationLocationCode, 48) ||
            ReducedOfferId.HasValue != ReducedDraftVersion.HasValue || ReducedOfferId == Guid.Empty ||
            ReducedDraftVersion is < 1 || (Action != "loss" && ReducedOfferId.HasValue) ||
            !ValidText(Reason, 240) || (ObservedContents is not null && Assessment != "match") ||
            (Action != "recover" && (SourceLocationId != DestinationLocationId || ConfirmedSourceLocationCode != ConfirmedDestinationLocationCode)))
            throw new Fault(400, "invalid_finished_disposition", "Check the action, physical bin labels, observed condition and confirmation.");
    }
}

internal sealed record FinishedDispositionStatus(string State, int Revision, Guid CommandId, Guid LossId)
{
    internal static FinishedDispositionStatus? Read(NpgsqlDataReader r, int index) => r.IsDBNull(index) ? null :
        new(r.GetString(index), r.GetInt32(index + 1), r.GetGuid(index + 2), r.GetGuid(index + 3));
}

internal sealed record FinishedDispositionEvidence(string Action, Guid ReferenceId, string Assessment,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? ObservedContents,
    string State, Guid LossId,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? ReducedOfferId = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? ReducedDraftVersion = null);

internal sealed class FinishedDispositions(NpgsqlDataSource db)
{
    private const string Kind = "finished-disposition";
    internal static bool Supported(HttpContext context) => context.Request.Headers["X-BrickVault-Finished-Dispositions"] == "1";
    private static Fault Upgrade() => new(426, "finished_dispositions_upgrade_required",
        "Update Workbench to review a finished item's physical loss, recovery and quarantine history.");
    internal static void Require(HttpContext context)
    {
        if (!Supported(context)) throw Upgrade();
    }

    internal static async Task RequireLegacyPosition(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token)
    {
        await using var query = Query(connection, tx, "SELECT 1 FROM brickvault.project_output_dispositions WHERE position_id=$1 LIMIT 1", id);
        if (await query.ExecuteScalarAsync(token) is not null) throw Upgrade();
    }

    public async Task<Receipt> Save(FinishedDispositionCommand command, Guid correlation, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        var receipt = new Receipt(command.CommandId, command.PositionId, command.ExpectedRevision + 1, Kind, correlation);
        try
        {
            await using var save = Query(connection, tx, """
                INSERT INTO brickvault.project_output_dispositions(command_id,position_id,revision,inspection_version,action,
                    reference_id,source_location_id,source_location_code,destination_location_id,destination_location_code,
                    assessment,observed_contents,reason,reduced_offer_id,reduced_draft_version)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                """, command.CommandId, command.PositionId, receipt.Revision, command.ExpectedInspectionVersion, command.Action,
                command.ReferenceId, command.SourceLocationId, command.ConfirmedSourceLocationCode, command.DestinationLocationId,
                command.ConfirmedDestinationLocationCode, command.Assessment, SetContents.Parameter(command.ObservedContents), command.Reason,
                Nullable(NpgsqlDbType.Uuid, command.ReducedOfferId), Nullable(NpgsqlDbType.Integer, command.ReducedDraftVersion));
            await save.ExecuteNonQueryAsync(token);
            await CommandJournal.Append(connection, tx, receipt, digest, "record-receiving", token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_ownership_conflict")
        {
            throw LotOwnership.FinishedConflict();
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_draft_reduction")
        {
            throw new Fault(409, "finished_draft_reduction", "Review the active offer and confirm its reduction with this loss.");
        }
        catch (PostgresException ex) when (Transfers.Rejection(ex) is { } fault) { throw fault; }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_disposition_stale" or "finished_disposition_position_revision"
            or "commands_kind_entity_id_revision_key")
        {
            throw new Fault(409, "revision_conflict", "Review the latest movement, inspection and referenced event before posting.");
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_disposition_invalid" or "finished_disposition_label")
        {
            throw new Fault(409, "invalid_finished_disposition", "Verify both bin scans, the reference, and the inspected identity and condition.");
        }
    }
}
