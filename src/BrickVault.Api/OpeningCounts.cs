using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OpeningCountCommand
{
    public required Guid CommandId { get; init; }
    public required Guid RunId { get; init; }
    public required Guid PositionId { get; init; }
    public required Guid LocationId { get; init; }
    public required int ExpectedRevision { get; init; }
    public required int ExpectedMovementVersion { get; init; }
    public required int ExpectedLocationRevision { get; init; }
    public required int ExpectedQuantity { get; init; }
    public required string Action { get; init; }
    public required string ConfirmedLocationCode { get; init; }
    public required int? CountedQuantity { get; init; }
    public required string Reason { get; init; }
    public required Guid? ShortageId { get; init; }
    public required Guid? WitnessId { get; init; }

    public void Validate()
    {
        if (CommandId == Guid.Empty || RunId == Guid.Empty || PositionId == Guid.Empty || LocationId == Guid.Empty ||
            ExpectedRevision is < 0 or int.MaxValue || ExpectedMovementVersion < 0 || ExpectedLocationRevision < 1 ||
            ExpectedQuantity < 0 || !OpeningPickCommand.Label(ConfirmedLocationCode, 48) ||
            !OpeningPickCommand.Label(Reason, 200) || Action is not ("observe" or "close") ||
            (Action == "observe" && (CountedQuantity is null or < 0 || ShortageId.HasValue || WitnessId.HasValue)) ||
            (Action == "close" && (CountedQuantity.HasValue || ShortageId.GetValueOrDefault() == Guid.Empty ||
                                   WitnessId.GetValueOrDefault() == Guid.Empty)))
            throw new Fault(400, "invalid_opening_count", "Confirm the opening position, bin, count or closing evidence and reason.");
    }
}

internal sealed record OpeningCountEvent(Guid Id, Guid CommandId, Guid CorrelationId, Guid RunId, Guid PositionId,
    Guid LocationId, int Revision, int MovementVersion, int LocationRevision, int LedgerQuantity, string Action,
    string LocationCode, int? CountedQuantity, string Reason, Guid? OpenShortageId, Guid? ShortageId, Guid? WitnessId,
    DateTime ObservedAt);

internal sealed record OpeningCountPage(string Scope, DateTime AsOf, bool Complete, FinancialOpeningPosition Position,
    int Revision, int MovementVersion, int LocationRevision, Guid? OpenShortageId, int? NextBefore,
    IReadOnlyList<OpeningCountEvent> Events);

internal sealed class OpeningCounts(NpgsqlDataSource db)
{
    private const int PageSize = 25;

    private static async Task Execute(NpgsqlConnection connection, NpgsqlTransaction tx, string sql,
        CancellationToken ct, params object[] args)
    {
        await using var statement = Query(connection, tx, sql, args);
        await statement.ExecuteNonQueryAsync(ct);
    }

    private static async Task<FinancialOpeningPosition> Position(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid positionId, CancellationToken ct)
    {
        FinancialOpeningPosition? position = null;
        await foreach (var entry in OpeningValuation.Read(connection, tx, ct, positionId: positionId))
        {
            if (position is not null || entry.Position.PositionId != positionId) throw OpeningValuation.Incomplete();
            position = entry.Position;
        }
        return position ?? throw new Fault(404, "unknown_opening_position", "This opening position was not found.");
    }

    public async Task<OpeningCountPage> Read(Guid positionId, int? before, Guid? commandId, CancellationToken ct)
    {
        if (positionId == Guid.Empty || before is <= 1 || commandId == Guid.Empty || (before.HasValue && commandId.HasValue))
            throw new Fault(400, "invalid_opening_count", "Choose a position and one count history reference.");
        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, ct);
        await Execute(connection, tx, "SET TRANSACTION READ ONLY", ct);
        await Migration.CheckWithin(connection, tx, ct);
        var position = await Position(connection, tx, positionId, ct);
        var state = await Rows(connection, tx, """
            SELECT transaction_timestamp(),revision,movement_version,location_revision,ledger_quantity,open_shortage_id
            FROM brickvault.opening_count_state WHERE run_id=$1 AND position_id=$2 AND location_id=$3
            """, r => (At: r.GetDateTime(0), Revision: r.GetInt32(1), Movement: r.GetInt32(2), Location: r.GetInt32(3),
                Quantity: r.GetInt32(4), Shortage: Optional<Guid>(r, 5)), ct, position.RunId, positionId, position.LocationId);
        if (state.Count != 1 || state[0].Quantity != position.BinQuantity ||
            state[0].Shortage.HasValue != position.CountShortageOpen) throw OpeningValuation.Incomplete();
        var current = state[0];
        if (before > current.Revision)
            throw new Fault(400, "invalid_opening_count", "Use the older counts link for this position.");
        var events = await Rows(connection, tx, """
            SELECT h.id,h.command_id,c.correlation_id,h.run_id,h.position_id,h.location_id,h.revision,
                   h.movement_version,h.location_revision,h.ledger_quantity,h.action,h.location_code,h.counted_quantity,
                   h.reason,h.open_shortage_id,h.shortage_id,h.witness_id,h.observed_at
            FROM brickvault.opening_count_history h
            JOIN brickvault.commands c ON c.command_id=h.command_id AND c.entity_id=h.id AND c.revision=h.revision
            WHERE h.run_id=$1 AND h.position_id=$2 AND h.location_id=$3 AND ($4::integer IS NULL OR h.revision<$4)
              AND ($5::uuid IS NULL OR h.command_id=$5)
            ORDER BY h.revision DESC LIMIT $6
            """, r => new OpeningCountEvent(r.GetGuid(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3), r.GetGuid(4),
                r.GetGuid(5), r.GetInt32(6), r.GetInt32(7), r.GetInt32(8), r.GetInt32(9), r.GetString(10),
                r.GetString(11), Optional<int>(r, 12), r.GetString(13), Optional<Guid>(r, 14), Optional<Guid>(r, 15),
                Optional<Guid>(r, 16), r.GetDateTime(17)), ct, position.RunId, positionId, position.LocationId,
                Nullable(NpgsqlDbType.Integer, before), Nullable(NpgsqlDbType.Uuid, commandId), PageSize);
        int? next = null;
        if (commandId.HasValue)
        {
            if (events.Count != 1)
                throw new Fault(404, "unknown_opening_count", "This position has no count receipt for that command.");
        }
        else
        {
            var first = before - 1 ?? current.Revision;
            if (events.Count != Math.Min(first, PageSize) || events.Where((row, i) => row.Revision != first - i).Any() ||
                (!before.HasValue && events.FirstOrDefault()?.OpenShortageId != current.Shortage))
                throw OpeningValuation.Incomplete();
            if (first > PageSize) next = events[^1].Revision;
        }
        return new("opening-counts", current.At, true, position, current.Revision, current.Movement,
            current.Location, current.Shortage, next, events);
    }

    public async Task<Receipt> Save(OpeningCountCommand command, Guid correlationId, CancellationToken ct)
    {
        command.Validate();
        var kind = command.Action == "observe" ? "opening-count" : "opening-count-close";
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(kind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(ct);
        await Migration.CheckWithin(connection, tx, ct);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, ct) is { } replay) return replay;

        // Reconcile under the same movement locks as the database guard. A
        // pick and inspected return can restore quantity without restoring the version.
        await Execute(connection, tx, "SELECT pg_advisory_xact_lock_shared(471139,145)", ct);
        await Execute(connection, tx, "SELECT pg_advisory_xact_lock(471139,65)", ct);
        await Execute(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)", ct);
        var position = await Position(connection, tx, command.PositionId, ct);
        if (position.RunId != command.RunId || position.LocationId != command.LocationId)
            throw new Fault(409, "opening_count_identity", "Select the original position and bin before counting.");
        var receipt = new Receipt(command.CommandId, Guid.NewGuid(), command.ExpectedRevision + 1, kind, correlationId);
        try
        {
            await Execute(connection, tx, """
                SELECT brickvault.post_opening_count($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
                """, ct, receipt.EntityId, command.CommandId, command.RunId, command.PositionId, command.LocationId,
                command.ExpectedRevision, command.ExpectedMovementVersion, command.ExpectedLocationRevision,
                command.ExpectedQuantity, command.Action, command.ConfirmedLocationCode,
                Nullable(NpgsqlDbType.Integer, command.CountedQuantity), command.Reason,
                Nullable(NpgsqlDbType.Uuid, command.ShortageId), Nullable(NpgsqlDbType.Uuid, command.WitnessId));
            await CommandJournal.Append(connection, tx, receipt, digest, null, ct);
            await tx.CommitAsync(ct);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_count_stale" or "opening_count_bin"
            or "opening_count_identity" or "opening_count_invalid" or "opening_count_witness")
        {
            throw e.ConstraintName switch
            {
                "opening_count_invalid" => new Fault(400, "invalid_opening_count", "Check the witnessed count and reason."),
                "opening_count_bin" => new Fault(409, e.ConstraintName, "Confirm a registered label for the selected bin."),
                "opening_count_witness" => new Fault(409, e.ConstraintName, "A later matching count is needed before closing the shortage."),
                "opening_count_identity" => new Fault(409, e.ConstraintName, "Check the original opening position, catalog and bin."),
                _ => new Fault(409, "opening_count_stale", "This position changed. Refresh the bin and count again.")
            };
        }
    }
}
