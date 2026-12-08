using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class LotOwnership(NpgsqlDataSource db)
{
    private const string Source = "bricklink-simulator";
    private const string BindKind = "sim-lot-bind";
    private const string RetireKind = "sim-lot-retire";
    private const string ResolveKind = "sim-order-lot-resolve";

    internal async Task<LotOwnershipPage> Get(string inventoryId, Guid? offerId, CancellationToken token)
    {
        if (!OrderRevisions.ParseOrderId(inventoryId, out var id) || offerId == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        return await Candidate(connection, tx, id, offerId, token);
    }

    internal async Task<OrderLotOwnershipPage> GetOrder(string orderId, int revision, CancellationToken token)
    {
        if (!OrderRevisions.ParseOrderId(orderId, out var id) || revision < 1) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var order = await AcceptedOrder(connection, tx, id, revision, token);
        return new(Source, orderId, revision, await OrderLines(connection, tx, id, order, order.Lines, token));
    }

    internal Task<Receipt> Bind(BindSimLotCommand command, Guid correlation, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.SweepId == Guid.Empty || command.OfferId == Guid.Empty ||
            !LotOwnershipRules.IsToken(command.SelectionToken) || !LotOwnershipRules.IsReason(command.Reason) ||
            !OrderRevisions.ParseOrderId(command.InventoryId, out var inventoryId)) throw Invalid();
        return Write(command.CommandId, BindKind, command, correlation, async (connection, tx) =>
        {
            // Share the inventory collector's gate so a concurrent sweep cannot replace the selected evidence mid-confirmation.
            await using (var sweepGate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,63)"))
                await sweepGate.ExecuteNonQueryAsync(token);
            await LockSourcePurchases(connection, tx, command.OfferId, token);
            await using (var catalog = Query(connection, tx, """
                SELECT c.id FROM brickvault.catalog c JOIN brickvault.offers o ON o.catalog_id=c.id WHERE o.id=$1 FOR SHARE OF c
                """, command.OfferId))
                await catalog.ExecuteNonQueryAsync(token);
            var selection = await Candidate(connection, tx, inventoryId, command.OfferId, token);
            if (selection.SweepId != command.SweepId || selection.SelectionToken != command.SelectionToken) throw Stale();
            if (selection.Reasons.Count != 0 || selection.Offer is null)
                throw new Fault(409, "lot_ownership_blocked", "The selected observation and offer are no longer eligible. Reload the comparison.");
            if (!LotOwnershipRules.ConfirmsSetContents(selection.Offer, command.SetContents))
                throw new Fault(409, "lot_set_contents_mismatch", "Confirm the observed box and instructions against the structured offer terms.");
            var id = Guid.NewGuid();
            await using var append = Query(connection, tx, """
                INSERT INTO brickvault.sim_lot_bindings(id,command_id,sweep_id,inventory_id,offer_id,reason,set_contents,offer_evidence)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                """, id, command.CommandId, command.SweepId, inventoryId, command.OfferId, command.Reason,
                SetContents.Parameter(command.SetContents), Evidence(selection.Offer));
            await append.ExecuteNonQueryAsync(token);
            return (id, 1);
        }, token);
    }

    internal Task<Receipt> Retire(RetireSimLotCommand command, Guid correlation, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.BindingId == Guid.Empty || !LotOwnershipRules.IsReason(command.Reason)) throw Invalid();
        return Write(command.CommandId, RetireKind, command, correlation, async (connection, tx) =>
        {
            var state = (await Rows(connection, tx, """
                SELECT r.binding_id IS NOT NULL FROM brickvault.sim_lot_bindings b
                LEFT JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id WHERE b.id=$1
                """, row => row.GetBoolean(0), token, command.BindingId));
            if (state.Count == 0) throw new Fault(404, "unknown_lot_binding", "That lot binding could not be found.");
            if (state[0]) throw new Fault(409, "lot_binding_retired", "That lot binding already has a retirement receipt.");
            await using var append = Query(connection, tx, """
                INSERT INTO brickvault.sim_lot_binding_retirements(binding_id,command_id,reason) VALUES ($1,$2,$3)
                """, command.BindingId, command.CommandId, command.Reason);
            await append.ExecuteNonQueryAsync(token);
            return (command.BindingId, 2);
        }, token);
    }

    internal Task<Receipt> Resolve(ResolveSimOrderLotCommand command, Guid correlation, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.Revision < 1 || !LotOwnershipRules.IsToken(command.SelectionToken) ||
            !OrderRevisions.ParseOrderId(command.OrderId, out var orderId) || !OrderRevisions.ParseOrderId(command.InventoryId, out var inventoryId))
            throw Invalid();
        return Write(command.CommandId, ResolveKind, command, correlation, async (connection, tx) =>
        {
            var order = await AcceptedOrder(connection, tx, orderId, command.Revision, token);
            var line = order.Lines.SingleOrDefault(l => l.InventoryId == command.InventoryId) ??
                throw new Fault(404, "unknown_order_lot", "The selected lot does not belong to that accepted order revision.");
            var bindings = await Bindings(connection, tx, [inventoryId], token);
            var (orderedAt, _) = LotOwnershipRules.OrderTime(order.DateOrdered, order.ObservedAt);
            var historical = MatchingBindings(bindings, orderedAt);
            if (historical.Count == 1) await LockSourcePurchases(connection, tx, historical[0].OfferId, token);
            var view = (await OrderLines(connection, tx, orderId, order, [line], token)).Single();
            if (view.State == "resolved") throw new Fault(409, "order_lot_already_resolved", "The selected line already has a resolution receipt.");
            if (view.SelectionToken != command.SelectionToken) throw Stale();
            var id = Guid.NewGuid();
            await using var append = Query(connection, tx, """
                INSERT INTO brickvault.sim_order_lot_resolutions(id,sequence_no,command_id,order_id,revision,inventory_id,binding_id,state,reason,backing)
                SELECT $1,COALESCE(max(sequence_no),0)+1,$2,$3,$4,$5,$6,$7,$8,$9 FROM brickvault.sim_order_lot_resolutions
                """, id, command.CommandId, orderId, command.Revision, inventoryId, Nullable(NpgsqlDbType.Uuid, view.Binding?.Id),
                view.State == "ready" ? "resolved" : "review", Nullable(NpgsqlDbType.Text, view.Reason), Evidence(view.Backing));
            await append.ExecuteNonQueryAsync(token);
            return (id, command.Revision);
        }, token);
    }

    private async Task<Receipt> Write<T>(Guid commandId, string kind, T command, Guid correlation,
        Func<NpgsqlConnection, NpgsqlTransaction, Task<(Guid Id, int Revision)>> effect, CancellationToken token)
    {
        var digest = LotOwnershipRules.Digest(kind, command);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, commandId, digest, token) is { } replay) return replay;
        await using var gate = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)");
        await gate.ExecuteNonQueryAsync(token);
        try
        {
            var result = await effect(connection, tx);
            var receipt = new Receipt(commandId, result.Id, result.Revision, kind, correlation);
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException error) when (error.ConstraintName is "sim_lot_interval" or "sim_order_lot_resolved_once")
        {
            throw Stale();
        }
    }

    private static async Task LockSourcePurchases(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offerId, CancellationToken token)
    {
        // A transfer stays within its source purchase. Original backing membership therefore fences all current positions.
        await using var command = Query(connection, tx, """
            SELECT p.id FROM brickvault.purchases p WHERE p.id IN (
                SELECT purchase_id FROM brickvault.offer_backing WHERE offer_id=$1 UNION
                SELECT purchase_id FROM brickvault.offers WHERE id=$1
            ) ORDER BY p.id FOR UPDATE
            """, offerId);
        await command.ExecuteNonQueryAsync(token);
    }

    private static NpgsqlParameter Evidence<T>(T data) => Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(data, Wire.Json));
    private static T ReadEvidence<T>(NpgsqlDataReader row, int index) => JsonSerializer.Deserialize<T>(row.GetString(index), Wire.Json)!;
    private static string? OptionalText(NpgsqlDataReader row, int index) => row.IsDBNull(index) ? null : row.GetString(index);
    private static string TokenFor<T>(string purpose, T selection) => Convert.ToHexString(LotOwnershipRules.Digest(purpose, selection));
    private static Fault Invalid() => new(400, "invalid_lot_ownership_command", "Choose exact simulator evidence and confirm the required details.");
    private static Fault Stale() => new(409, "lot_ownership_stale", "The selected lot evidence changed. Reload and compare the current evidence.");
    private static string DecimalId(long id) => id.ToString(CultureInfo.InvariantCulture);
}
