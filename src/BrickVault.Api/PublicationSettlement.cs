using System.Text.Json;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication
{
    private static bool SettlementReady(Intent row) => row.Fenced && !row.RefreshRequested &&
        row.Reason == "settlement_evidence_ready" && DateTime.UtcNow - row.UpdatedAt <= TimeSpan.FromMinutes(5);

    private static async Task<StoreCheckpoint?> CheckSettlementStore(SimulatedStoreClient client, Guid expectedStore, CancellationToken token)
    {
        try { return await ReadStoreCheckpoint(client, token, expectedStore); }
        catch (Exception e) when (e is InvalidOperationException or JsonException or KeyNotFoundException or FormatException)
        { return null; }
    }

    private async Task<PublicationWork> Settle(NpgsqlConnection connection, Intent row, SimulatedStoreClient store,
        PublicationWire wire, SimulatedOrderClient orders, Guid expectedStore, CancellationToken token)
    {
        var first = await CheckSettlementStore(store, expectedStore, token);
        var observation = first is null ? new PublicationObservation([], "simulator_quiescence_unverified", null) :
            await wire.Read(token, expectedStore: expectedStore);
        var clean = false;
        if (first is not null && observation.Failure is null && observation.StoreId == first.StoreId)
        {
            var sweep = await new OrderDiscovery(db).Discover(Guid.NewGuid(), orders, token);
            var last = await CheckSettlementStore(store, expectedStore, token);
            await using var check = await connection.BeginTransactionAsync(token);
            clean = first == last && sweep.Status == "complete" && !await OpenOrders(connection, check, sweep.Id, token);
            await check.CommitAsync(token);
        }
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var current = await One(connection, tx, row.Id, token);
        if (!current.Fenced || !current.RefreshRequested || current.Revision != row.Revision)
            return new(row.Id, "review_changed", 3);
        var original = (await Rows(connection, tx, """
            SELECT store_id,evidence FROM brickvault.sim_publication_reads
            WHERE intent_id=$1 AND purpose='preflight' AND complete ORDER BY observed_at DESC,id LIMIT 1
            """, r => (Store: Optional<Guid>(r, 0), Lots: Read<PublicationListing[]>(r, 1)), token, row.Id)).SingleOrDefault();
        clean &= original.Store is not null && first?.StoreId == original.Store;
        var close = row.Reason == "close_settlement";
        if (clean && close)
        {
            var prior = (await Rows(connection, tx, """
                SELECT store_id,received_writes,evidence FROM brickvault.sim_publication_reads
                WHERE intent_id=$1 AND purpose='settlement' AND complete AND observed_at >= clock_timestamp()-interval '5 minutes'
                ORDER BY observed_at DESC,id LIMIT 1
                """, r => (Store: Optional<Guid>(r, 0), Writes: Optional<long>(r, 1), Lots: Read<PublicationListing[]>(r, 2)), token, row.Id))
                .SingleOrDefault();
            clean = prior.Store == first!.StoreId && prior.Writes == first.ReceivedWrites && prior.Lots is not null &&
                    Differences(prior.Lots, observation.Listings).Length == 0;
        }
        var reason = !clean ? "settlement_evidence_incomplete_or_changed" : close ? "operator_closed_unattributed" : "settlement_evidence_ready";
        await RecordRead(connection, tx, row.Id, "settlement", observation with {
            ReceivedWrites = first?.ReceivedWrites, Failure = clean ? null : reason }, token);
        var resolved = current with { Reason = reason, RefreshRequested = false };
        if (clean)
        {
            var observed = Selected(observation, current.Before?.InventoryId ?? current.Outcome?.ReturnedInventoryId);
            var converged = current.Command.Operation is not ("create" or "delete") && current.Desired is not null &&
                            PublicationRules.Same(current.Desired, observed);
            resolved = resolved with { Observed = observed, Affected = Differences(original.Lots!, observation.Listings),
                Fenced = !close, State = converged ? "observed-converged" : close ? "cancelled" : "uncertain" };
            if (close)
                foreach (var queued in await Load(connection, tx, "WHERE state='queued' ORDER BY id", token))
                    await Change(connection, tx, queued with { State = "blocked", Reason = "fresh_approval_after_uncertain_write" }, token);
        }
        await Change(connection, tx, resolved, token);
        await tx.CommitAsync(token);
        return new(row.Id, resolved.State, 3);
    }
}
