using System.Data;
using System.Globalization;
using System.Text.Json.Serialization;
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

    internal static bool Label(string value, int max) => !string.IsNullOrWhiteSpace(value)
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

internal sealed record OpeningPackCommand
{
    public required Guid CommandId { get; init; }
    public required Guid RunId { get; init; }
    public required Guid OrderId { get; init; }
    public required Guid ClaimId { get; init; }
    public required Guid PositionId { get; init; }
    public required int ExpectedOrderRevision { get; init; }
    public required int ExpectedVersion { get; init; }
    public required string Action { get; init; }
    public required string ConfirmedOrder { get; init; }
    public required Guid PickId { get; init; }
    public required Guid? PackId { get; init; }
    public required Guid? ParcelId { get; init; }
    public required string ParcelLabel { get; init; }
    public required string ToteCode { get; init; }
    public required string ItemNumber { get; init; }
    public required int ColorId { get; init; }
    public required string Condition { get; init; }
    public required int Quantity { get; init; }

    internal long Validate()
    {
        if (CommandId == Guid.Empty || RunId == Guid.Empty || OrderId == Guid.Empty || ClaimId == Guid.Empty ||
            PositionId == Guid.Empty || PickId == Guid.Empty || ExpectedOrderRevision < 1 || ExpectedVersion is < 1 or int.MaxValue ||
            Action is not ("pack" or "unpack") || (Action == "unpack") != PackId.HasValue || PackId == Guid.Empty ||
            ParcelId == Guid.Empty || (Action == "unpack" && ParcelId is null) ||
            !OrderRevisions.ParseOrderId(ConfirmedOrder, out var remote) ||
            !OpeningPickCommand.Label(ParcelLabel, 64) || !OpeningPickCommand.Label(ToteCode, 64) ||
            !OpeningPickCommand.Label(ItemNumber, 64) || ColorId < 0 || Condition is not ("N" or "U") ||
            Quantity is < 1 or > 1_000_000)
            throw new Fault(400, "invalid_opening_pack", "Confirm the order, tote, parcel, item and quantity.");
        return remote;
    }
}

internal sealed record OpeningPickSource(Guid ClaimId, Guid PositionId, Guid LocationId, Guid CatalogId,
    string BinCode, string ItemNumber, string Condition, int ColorId, int Reserved, int InTote, int Pickable,
    string UnitCostUsd, string Status, int Packed, int Shipped,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] bool CountShortageOpen = false);
internal sealed record OpeningPickEvent(Guid Id, Guid CommandId, Guid ClaimId, Guid PositionId, Guid? PickId,
    int Version, int OrderRevision, string Action, string BinCode, string ToteCode, string Condition, int Quantity,
    int RemainingInTote, string CostUsd, DateTime RecordedAt, Guid? ParcelId, string? ParcelLabel,
    Guid? PackId, int RemainingInParcel, int Shipped);
internal sealed record OpeningPickPage(Guid RunId, Guid OrderId, string RemoteOrder, int OrderRevision, int Version,
    IReadOnlyList<OpeningPickSource> Sources, IReadOnlyList<OpeningPickEvent> Events, IReadOnlyList<OpeningParcel> Parcels, string? ShipmentAction);

internal sealed partial class OpeningPicks(NpgsqlDataSource db)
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

    // Serialize forward commands with a one-time admission. Check the
    // roster in a separate statement after the exclusive writer commits.
    internal static async Task LockAdmission(NpgsqlConnection c, NpgsqlTransaction tx, CancellationToken ct)
    {
        await using var guard = Query(c, tx, "SELECT pg_advisory_xact_lock_shared(471139,145)");
        await guard.ExecuteNonQueryAsync(ct);
    }

    // Only a proven claim can select opening parcels. A sale observed after
    // admission can name a reviewed lot without having any physical claim.
    // Keep existing receipt history visible but block new shipping activity.
    internal readonly record struct OrderScope(bool? OpeningReady, bool MissingOpeningClaim, bool Protected = false)
    {
        internal bool Blocked => OpeningReady is false || MissingOpeningClaim || Protected;
    }

    internal static async Task<OrderScope> Scope(NpgsqlConnection c, NpgsqlTransaction tx, long id, CancellationToken ct)
    {
        if (!await Admitted(c, tx, ct)) return default;
        if (await OpeningReservations.Protected(c, tx, id, ct)) return new(null, false, true);
        await using var read = Query(c, tx, "SELECT ready FROM brickvault.opening_shipping_orders WHERE order_id=$1", id);
        if (await read.ExecuteScalarAsync(ct) is bool ready) return new(ready, false);
        return new(null, await ReferencesAdmittedLot(c, tx, id, ct));
    }

    internal static async Task<bool> ReferencesAdmittedLot(NpgsqlConnection c, NpgsqlTransaction tx, long id, CancellationToken ct)
    {
        await using var missing = Query(c, tx, """
            SELECT 1 FROM brickvault.fulfillment_order_queue q
            JOIN brickvault.sim_order_revisions r ON (r.order_id,r.revision)=(q.order_id,q.revision)
            CROSS JOIN LATERAL jsonb_array_elements(r.evidence->'lines') line
            JOIN brickvault.opening_stock_scopes s ON s.listing=line->>'inventoryId'
            WHERE q.order_id=$1 LIMIT 1
            """, id);
        return await missing.ExecuteScalarAsync(ct) is not null;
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
                   color_id,reserved,loose,CASE WHEN ready AND open_shortage_id IS NULL THEN in_bin ELSE 0 END,
                   unit_cost_minor,ready,packed,order_number,shipped,open_shortage_id IS NOT NULL
            FROM brickvault.opening_pack_sources LEFT JOIN brickvault.opening_count_shortages USING(run_id,position_id)
            WHERE run_id=$1 AND order_id=$2
            ORDER BY bin_code COLLATE "C",listing COLLATE "C",position_id,claim_id
            """, r => (Revision: r.GetInt32(0), RemoteOrder: r.GetString(15), Source: new OpeningPickSource(r.GetGuid(1), r.GetGuid(2), r.GetGuid(3),
                r.GetGuid(4), r.GetString(5), r.GetString(6), r.GetString(7), r.GetInt32(8), r.GetInt32(9),
                r.GetInt32(10), r.GetInt32(11), Dollars(r.GetDecimal(12)), r.GetBoolean(13) ? "ready" : "review", r.GetInt32(14), r.GetInt32(16), r.GetBoolean(17))),
            ct, runId, orderId);
        if (claims.Count == 0)
            throw new Fault(404, "unknown_opening_order", "No admitted customer allocations were found for this order.");
        var events = await Rows(connection, tx, """
            SELECT id,command_id,claim_id,position_id,pick_id,version,order_revision,action,bin_code,tote_code,
                   observed_condition,quantity,remaining_in_tote,cost_minor,recorded_at,
                   parcel_id,parcel_label,pack_id,remaining_in_parcel,shipped
            FROM brickvault.opening_pick_history WHERE run_id=$1 AND order_id=$2 ORDER BY version
            """, r => new OpeningPickEvent(r.GetGuid(0), r.GetGuid(1), r.GetGuid(2), r.GetGuid(3), Optional<Guid>(r, 4),
                r.GetInt32(5), r.GetInt32(6), r.GetString(7), r.GetString(8), r.GetString(9), r.GetString(10),
                r.GetInt32(11), r.GetInt32(12), Dollars(r.GetDecimal(13)), r.GetDateTime(14), Optional<Guid>(r, 15),
                r.IsDBNull(16) ? null : r.GetString(16), Optional<Guid>(r, 17), r.GetInt32(18), r.GetInt32(19)), ct, runId, orderId);
        List<OpeningParcel> parcels = events.Any(e => e.ParcelId.HasValue) &&
            OrderRevisions.ParseOrderId(claims[0].RemoteOrder, out var remote)
            ? await ParcelHistory(connection, tx, remote, ct) : [];
        var version = Math.Max(events.LastOrDefault()?.Version ?? 0, parcels.Max(p => p.HandoffVersion) ?? 0);
        string? shipment = null;
        if (parcels.Any(p => p.HandoffId.HasValue) && OrderRevisions.ParseOrderId(claims[0].RemoteOrder, out var customer))
        {
            await using var command = Query(connection, tx,
                "SELECT action FROM brickvault.opening_dispatch_status WHERE remote_order=$1", customer);
            var action = await command.ExecuteScalarAsync(ct) as string;
            if (action == "opening-dispatch-review" || claims.All(row => row.Source.Reserved == 0))
                shipment = action ?? "opening-reconcile";
        }
        return new(runId, orderId, claims[0].RemoteOrder, claims[0].Revision, version,
            claims.Select(row => row.Source).ToList(), events, parcels, shipment);
    }

    internal Task<Receipt> Save(OpeningPickCommand cmd, Guid correlationId, CancellationToken ct)
    {
        cmd.Validate();
        return SaveMovement(Kind, cmd.CommandId, cmd.ExpectedVersion, LotOwnershipRules.Digest(Kind, cmd),
            (c, tx, eventId) => Query(c, tx, """
                SELECT brickvault.post_opening_pick($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
                """, eventId, cmd.CommandId, cmd.RunId, cmd.OrderId, cmd.ClaimId, cmd.PositionId,
                cmd.ExpectedOrderRevision, cmd.ExpectedVersion, cmd.Action, cmd.BinCode, cmd.ToteCode, cmd.Condition,
                cmd.Quantity, Nullable(NpgsqlDbType.Uuid, cmd.PickId), cmd.ItemNumber, cmd.ColorId), correlationId, ct);
    }

    internal Task<Receipt> Pack(OpeningPackCommand cmd, Guid correlationId, CancellationToken ct)
    {
        const string kind = "fulfillment-opening-pack";
        var remote = cmd.Validate();
        return SaveMovement(kind, cmd.CommandId, cmd.ExpectedVersion, LotOwnershipRules.Digest(kind, cmd),
            (c, tx, eventId) => Query(c, tx, """
                SELECT brickvault.post_opening_pack($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
                """, eventId, cmd.CommandId, cmd.RunId, cmd.OrderId, cmd.ClaimId, cmd.PositionId,
                cmd.ExpectedOrderRevision, cmd.ExpectedVersion, cmd.Action, remote, cmd.ToteCode, cmd.ItemNumber,
                cmd.ColorId, cmd.Condition, cmd.Quantity, cmd.PickId, Nullable(NpgsqlDbType.Uuid, cmd.PackId),
                Nullable(NpgsqlDbType.Uuid, cmd.ParcelId), cmd.ParcelLabel), correlationId, ct);
    }

    private async Task<Receipt> SaveMovement(string kind, Guid commandId, int version, byte[] digest,
        Func<NpgsqlConnection, NpgsqlTransaction, Guid, NpgsqlCommand> movement, Guid correlationId, CancellationToken ct)
    {
        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(ct);
        await Migration.CheckWithin(connection, tx, ct);
        if (await CommandJournal.Replay(connection, tx, commandId, digest, ct) is { } replay) return replay;
        var receipt = new Receipt(commandId, Guid.NewGuid(), version + 1, kind, correlationId);
        try
        {
            if (kind == "fulfillment-opening-handoff") await FulfillmentCustody.StampGeneration(connection, tx, ct);
            await using var write = movement(connection, tx, receipt.EntityId);
            await write.ExecuteNonQueryAsync(ct);
            await CommandJournal.Append(connection, tx, receipt, digest, null, ct);
            await tx.CommitAsync(ct);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_handoff_stale" or "opening_handoff_identity")
        {
            throw new Fault(409, e.ConstraintName!, "Refresh shipping and check the current parcel, contents and tracking number.");
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_parcel_conflict" or "opening_parcel_labels")
        {
            throw new Fault(409, "opening_parcel_conflict", "That parcel label is in use. Select its parcel or scan a new label.");
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_pack_order" or "opening_pack_source")
        {
            throw new Fault(409, e.ConstraintName!, "Confirm the order, parcel and the packing entry you inspected.");
        }
        catch (PostgresException e) when (e.ConstraintName == "opening_pick_shortage")
        {
            throw new Fault(409, "opening_pick_shortage", "Resolve the count shortage for this opening position before picking.");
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
