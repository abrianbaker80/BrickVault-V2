using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedInspectionCommand(Guid CommandId, Guid PositionId,
    int ExpectedRevision, [property: JsonRequired] int ExpectedInspectionVersion, Guid LocationId,
    string ConfirmedLocationCode, [property: JsonRequired] int CountedQuantity, string Assessment,
    string Reason, [property: JsonRequired] bool CloseReview,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? ObservedContents = null)
{
    private static bool TextFits(string? value, int max) => value is { Length: > 0 } &&
        value.Length <= max && value == value.Trim() && !value.Any(char.IsControl);

    public void Validate()
    {
        var valid = CountedQuantity switch
        {
            0 => Assessment == "missing",
            1 => Assessment is "match" or "damaged" or "mismatch" or "uncertain",
            >= 2 and <= 1_000_000 => Assessment == "extra",
            _ => false
        };
        if (!valid || CommandId == Guid.Empty || PositionId == Guid.Empty || LocationId == Guid.Empty ||
            ExpectedRevision < 1 || ExpectedInspectionVersion is < 0 or int.MaxValue ||
            !TextFits(ConfirmedLocationCode, 48) || !TextFits(Reason, 240) ||
            (Assessment != "match" && (ObservedContents is not null || CloseReview)))
            throw new Fault(400, "invalid_finished_inspection", "Check the bin, quantity, inspection result and reason.");
    }
}

internal sealed record FinishedInspectionRow(Guid CommandId, Guid CorrelationId, int Version, int StockRevision,
    Guid LocationId, int LocationRevision, string LocationCode, int CountedQuantity, string Assessment,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? ObservedContents,
    string Reason, bool ClosedReview, bool ReviewRequired,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? DiscrepancyId, DateTime RecordedAt);

internal sealed record FinishedInspectionHistory(Guid PositionId, Guid LocationId, int Revision,
    int InspectionVersion, bool ReviewRequired, List<FinishedInspectionRow> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? NextBefore,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDispositionStatus? Disposition = null);

internal sealed record FinishedInspectionStatus(int Version, int StockRevision, int CountedQuantity,
    string Assessment, bool ReviewRequired, bool Current)
{
    // The last inspection remains evidence after a move. It does not witness the new bin.
    internal static FinishedInspectionStatus? Read(NpgsqlDataReader reader, int index) =>
        reader.GetInt32(index) == 0 ? null : new(reader.GetInt32(index), reader.GetInt32(index + 1),
            reader.GetInt32(index + 2), reader.GetString(index + 3), reader.GetBoolean(index + 4),
            reader.GetInt32(index + 1) == reader.GetInt32(index + 5));

    internal static void Require(HttpContext context)
    {
        if (context.Request.Headers["X-BrickVault-Finished-Inspections"] != "1")
            throw new Fault(426, "finished_inspections_upgrade_required", "Update Workbench to see finished item counts and reviews.");
    }
}

internal sealed class FinishedInspections(NpgsqlDataSource db)
{
    private const string Kind = "finished-inspection";

    public async Task<Receipt> Save(FinishedInspectionCommand command, Guid correlation, CancellationToken token, bool dispositionsSupported = true)
    {
        command.Validate();
        var digest = Digest(command);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        if (!dispositionsSupported) await FinishedDispositions.RequireLegacyPosition(connection, tx, command.PositionId, token);
        try
        {
            var receipt = await Append(connection, tx, command, correlation, digest, dispositionsSupported, token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (ex.ConstraintName == "finished_tote_occupied")
        {
            throw new Fault(409, "finished_tote_occupied", "Inspect the picked unit in its order before returning it to a bin.");
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_inspection_stale" or
            "finished_inspection_position_version" or "commands_kind_entity_id_revision_key")
        {
            throw new Fault(409, "revision_conflict", "This item moved or another inspection was saved. Review the current item and count again.");
        }
        catch (PostgresException ex) when (ex.ConstraintName is "finished_inspection_label" or "finished_inspection_invalid"
            or "finished_inspection_close")
        {
            throw new Fault(409, "invalid_finished_inspection", ex.ConstraintName switch
            {
                "finished_inspection_label" => "Check the physical label of this item's current bin.",
                "finished_inspection_close" => "Only a matching single unit can close an open review. Check all recorded details.",
                _ => "Verify the count and inspection details. For a matching set check both the box and printed instructions."
            });
        }
    }

    private static byte[] Digest(FinishedInspectionCommand command) =>
        SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));

    // The custody command owns replay. The linked inspection gets its own
    // immutable receipt and uses the same guard and journal as a manual count.
    internal static async Task RecordReturn(NpgsqlConnection connection, NpgsqlTransaction tx,
        FinishedInspectionCommand command, CancellationToken token)
    {
        command.Validate();
        await Append(connection, tx, command, Guid.NewGuid(), Digest(command), true, token);
    }

    private static async Task<Receipt> Append(NpgsqlConnection connection, NpgsqlTransaction tx,
        FinishedInspectionCommand command, Guid correlation, byte[] digest, bool dispositionsSupported, CancellationToken token)
    {
        var receipt = new Receipt(command.CommandId, command.PositionId, command.ExpectedInspectionVersion + 1, Kind, correlation);
        await using var save = Query(connection, tx, """
            INSERT INTO brickvault.project_output_inspections(command_id,position_id,version,stock_revision,location_id,
                location_code,counted_quantity,assessment,observed_contents,reason,closed_review)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            """, receipt.CommandId, receipt.EntityId, receipt.Revision, command.ExpectedRevision, command.LocationId,
            command.ConfirmedLocationCode, command.CountedQuantity, command.Assessment,
            SetContents.Parameter(command.ObservedContents), command.Reason, command.CloseReview);
        await save.ExecuteNonQueryAsync(token);
        // The guard holds the origin lock here, including after a concurrent disposition.
        if (!dispositionsSupported) await FinishedDispositions.RequireLegacyPosition(connection, tx, command.PositionId, token);
        await CommandJournal.Append(connection, tx, receipt, digest, "record-receiving", token);
        return receipt;
    }

    public async Task<FinishedInspectionHistory> History(Guid positionId, int? before, CancellationToken token)
    {
        if (positionId == Guid.Empty || before is < 1) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var current = await Rows(connection, tx, """
            SELECT location_id,revision,inspection_version,review_required,disposition_state,disposition_revision,disposition_id,loss_id
            FROM brickvault.current_project_outputs WHERE command_id=$1
            """, r => (Bin: r.GetGuid(0), Revision: r.GetInt32(1), Version: r.GetInt32(2), Review: r.GetBoolean(3), Disposition: FinishedDispositionStatus.Read(r, 4)), token, positionId);
        if (current.Count == 0) throw new Fault(404, "unknown_finished_item", "This finished item could not be found.");
        var rows = await Rows(connection, tx, """
            SELECT t.command_id,c.correlation_id,t.version,t.stock_revision,t.location_id,t.location_revision,t.location_code,
                   t.counted_quantity,t.assessment,t.observed_contents,t.reason,t.closed_review,t.review_required,
                   t.discrepancy_id,t.recorded_at
            FROM brickvault.project_output_inspections t JOIN brickvault.commands c USING(command_id)
            WHERE t.position_id=$1 AND ($2::integer IS NULL OR t.version<$2)
            ORDER BY t.version DESC LIMIT 26
            """, r => new FinishedInspectionRow(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetInt32(3),
                r.GetGuid(4),r.GetInt32(5),r.GetString(6),r.GetInt32(7),r.GetString(8),SetContents.Read(r,9),
                r.GetString(10),r.GetBoolean(11),r.GetBoolean(12),Optional<Guid>(r,13),r.GetDateTime(14)), token,
            positionId, Nullable(NpgsqlDbType.Integer, before));
        int? next = null;
        if (rows.Count > 25)
        {
            rows.RemoveAt(25);
            next = rows[^1].Version;
        }
        var item = current.Single();
        return new(positionId, item.Bin, item.Revision, item.Version, item.Review, rows, next, item.Disposition);
    }
}
