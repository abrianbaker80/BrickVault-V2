using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OpeningPickCommand
{
    public required Guid CommandId { get; init; }
    public required Guid RunId { get; init; }
    public required Guid OrderId { get; init; }
    public required Guid ClaimId { get; init; }
    public required Guid PositionId { get; init; }
    public required int ExpectedOrderRevision { get; init; }
    public required int ExpectedVersion { get; init; }
    public required string Action { get; init; }
    public required string BinCode { get; init; }
    public required string ToteCode { get; init; }
    public required string ItemNumber { get; init; }
    public required int ColorId { get; init; }
    public required string Condition { get; init; }
    public required int Quantity { get; init; }
    public required Guid? PickId { get; init; }

    private static bool Label(string value, int max) => !string.IsNullOrWhiteSpace(value)
        && value.Length <= max && value.Trim() == value && !value.Any(char.IsControl);

    internal void Validate()
    {
        if (CommandId == Guid.Empty || RunId == Guid.Empty || OrderId == Guid.Empty || ClaimId == Guid.Empty ||
            PositionId == Guid.Empty || ExpectedOrderRevision < 1 || ExpectedVersion is < 0 or int.MaxValue ||
            Action is not ("pick" or "inspect-return") || (Action == "pick") == PickId.HasValue || PickId == Guid.Empty ||
            !Label(ItemNumber, 64) || ColorId < 0 || !Label(BinCode, 48) || !Label(ToteCode, 64) || Condition is not ("N" or "U") || Quantity is < 1 or > 1_000_000)
            throw new Fault(400, "invalid_opening_pick", "Confirm the order, source, tote, condition and quantity.");
    }
}

internal sealed record OpeningPickSource(Guid ClaimId, Guid PositionId, Guid LocationId, Guid CatalogId,
    string BinCode, string ItemNumber, string Condition, int ColorId, int Reserved, int InTote, int Pickable,
    string UnitCostUsd, string Status);
internal sealed record OpeningPickEvent(Guid Id, Guid CommandId, Guid ClaimId, Guid PositionId, Guid? PickId,
    int Version, int OrderRevision, string Action, string BinCode, string ToteCode, string Condition, int Quantity,
    int RemainingInTote, string CostUsd, DateTime RecordedAt);
internal sealed record OpeningPickPage(Guid RunId, Guid OrderId, int OrderRevision, int Version,
    IReadOnlyList<OpeningPickSource> Sources, IReadOnlyList<OpeningPickEvent> Events);

internal sealed class OpeningPicks(NpgsqlDataSource db)
{
    private const string Kind = "fulfillment-opening-pick";

    private static string Dollars(decimal minor) => (minor / 100m).ToString("0.000", CultureInfo.InvariantCulture);

    internal async Task<OpeningPickPage> Get(Guid runId, Guid orderId, CancellationToken ct)
    {
        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, ct);
        await Migration.CheckWithin(connection, tx, ct);
        return await Read(connection, tx, runId, orderId, ct);
    }

    internal static async Task<bool> Admitted(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken ct)
    {
        await using var exists = Query(connection, tx, "SELECT 1 FROM brickvault.opening_stock_scopes LIMIT 1");
        return await exists.ExecuteScalarAsync(ct) is not null;
    }

    // Read both origins in the order's existing repeatable-read transaction.
    internal static async Task<OpeningPickPage?> ForOrder(NpgsqlConnection connection, NpgsqlTransaction tx,
        long remoteOrder, CancellationToken ct)
    {
        if (!await Admitted(connection, tx, ct)) return null;
        var keys = await Rows(connection, tx, """
            SELECT DISTINCT run_id,order_id FROM brickvault.opening_pick_sources WHERE remote_order=$1
            """, r => (Run: r.GetGuid(0), Order: r.GetGuid(1)), ct, remoteOrder);
        if (keys.Count == 0) return null;
        if (keys.Count != 1)
            throw new Fault(409, "ambiguous_opening_order", "Review the competing order records before moving stock.");
        return await Read(connection, tx, keys[0].Run, keys[0].Order, ct);
    }

    private static async Task<OpeningPickPage> Read(NpgsqlConnection connection, NpgsqlTransaction tx, Guid runId,
        Guid orderId, CancellationToken ct)
    {
        var claims = await Rows(connection, tx, """
            SELECT order_revision,claim_id,position_id,location_id,catalog_id,bin_code,item_number,condition_code,
                   color_id,reserved,in_tote,CASE WHEN ready THEN reserved-in_tote ELSE 0 END,unit_cost_minor,ready
            FROM brickvault.opening_pick_sources WHERE run_id=$1 AND order_id=$2
            ORDER BY bin_code COLLATE "C",listing COLLATE "C",position_id,claim_id
            """, r => (Revision: r.GetInt32(0), Source: new OpeningPickSource(r.GetGuid(1), r.GetGuid(2), r.GetGuid(3),
                r.GetGuid(4), r.GetString(5), r.GetString(6), r.GetString(7), r.GetInt32(8), r.GetInt32(9),
                r.GetInt32(10), r.GetInt32(11), Dollars(r.GetDecimal(12)), r.GetBoolean(13) ? "ready" : "review")),
            ct, runId, orderId);
        if (claims.Count == 0)
            throw new Fault(404, "unknown_opening_order", "No admitted customer allocations were found for this order.");
        var events = await Rows(connection, tx, """
            SELECT id,command_id,claim_id,position_id,pick_id,version,order_revision,action,bin_code,tote_code,
                   observed_condition,quantity,remaining_in_tote,cost_minor,recorded_at
            FROM brickvault.opening_pick_history WHERE run_id=$1 AND order_id=$2 ORDER BY version
            """, r => new OpeningPickEvent(r.GetGuid(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3), Optional<Guid>(r, 4),
                r.GetInt32(5), r.GetInt32(6), r.GetString(7), r.GetString(8), r.GetString(9), r.GetString(10),
                r.GetInt32(11), r.GetInt32(12), Dollars(r.GetDecimal(13)), r.GetDateTime(14)), ct, runId, orderId);
        return new(runId, orderId, claims[0].Revision, events.LastOrDefault()?.Version ?? 0,
            claims.Select(row => row.Source).ToList(), events);
    }

    internal async Task<Receipt> Save(OpeningPickCommand cmd, Guid correlationId, CancellationToken ct)
    {
        cmd.Validate();
        var digest = LotOwnershipRules.Digest(Kind, cmd);
        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(ct);
        await Migration.CheckWithin(connection, tx, ct);
        if (await CommandJournal.Replay(connection, tx, cmd.CommandId, digest, ct) is { } replay) return replay;
        var receipt = new Receipt(cmd.CommandId, Guid.NewGuid(), cmd.ExpectedVersion + 1, Kind, correlationId);
        try
        {
            await using var write = Query(connection, tx, """
                SELECT brickvault.post_opening_pick($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
                """, receipt.EntityId, cmd.CommandId, cmd.RunId, cmd.OrderId, cmd.ClaimId, cmd.PositionId,
                cmd.ExpectedOrderRevision, cmd.ExpectedVersion, cmd.Action, cmd.BinCode, cmd.ToteCode, cmd.Condition,
                cmd.Quantity, Nullable(NpgsqlDbType.Uuid, cmd.PickId), cmd.ItemNumber, cmd.ColorId);
            await write.ExecuteNonQueryAsync(ct);
            await CommandJournal.Append(connection, tx, receipt, digest, null, ct);
            await tx.CommitAsync(ct);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName == "location_capacity_exceeded")
        {
            throw LocationCapacities.Rejection(e);
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_pick_stale" or "opening_pick_review"
            or "opening_pick_bin" or "opening_pick_identity" or "opening_pick_tote" or "location_destination_archived"
            or "fulfillment_cost_quantity" or "fulfillment_cost_origin")
        {
            throw new Fault(409, e.ConstraintName!, "Review the latest order and verify the original allocation, bin and tote.");
        }
    }
}
