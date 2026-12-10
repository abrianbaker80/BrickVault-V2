using System.Text.Json;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication
{
    internal static string? RestoreGeneration => Environment.GetEnvironmentVariable("BV_PUBLICATION_GENERATION");
    private sealed record StoreCheckpoint(Guid StoreId, long ReceivedWrites);

    private static async Task<StoreCheckpoint> ReadStoreCheckpoint(SimulatedStoreClient simulator, CancellationToken token,
        Guid? requiredStore = null)
    {
        var (bytes, failure) = await simulator.Read("simulator/checkpoint", MarketplaceCallKind.Confirmation, token, requiredStore);
        if (failure == "simulator_identity_unverified")
            throw new StartupFault("restored_simulator_identity_mismatch");
        if (failure is not null || bytes is null) throw new StartupFault("simulator_checkpoint_unavailable");
        using var document = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false });
        var root = document.RootElement;
        var data = root.GetProperty("data");
        if (!data.GetProperty("storeId").TryGetGuid(out var id) || id == Guid.Empty ||
            !root.GetProperty("meta").GetProperty("simulator_id").TryGetGuid(out var stampedId) || stampedId != id ||
            !data.GetProperty("receivedWrites").TryGetInt64(out var writes) || writes < 0 ||
            !data.GetProperty("pendingWrites").TryGetInt32(out var pending) || pending != 0)
            throw new StartupFault("simulator_quiescence_unverified");
        return new(id, writes);
    }

    internal async Task<Guid> IdentifySimulator(int port, CancellationToken token)
    {
        using var store = new SimulatedStoreClient(port, new MarketplaceAdmission(db));
        return (await ReadStoreCheckpoint(store, token)).StoreId;
    }

    internal async Task<object> QualifyRestoredPublisher(int port, CancellationToken token)
    {
        var reason = Environment.GetEnvironmentVariable("BV_PUBLICATION_RECOVERY_REASON");
        if (!Guid.TryParseExact(RestoreGeneration, "D", out var generation) || !PublicationRules.ValidReason(reason))
            throw new StartupFault("restore_generation_and_reason_required");
        var stored = Environment.GetEnvironmentVariable("BV_PUBLICATION_STORE_ID");
        var commissioning = stored is null && Environment.GetEnvironmentVariable("BV_PUBLICATION_ALLOW_FIRST_COMMISSION") == "true";
        var expectedStore = Guid.Empty;
        if (!commissioning && (!Guid.TryParseExact(stored, "D", out expectedStore) || expectedStore == Guid.Empty))
            throw new StartupFault("restored_simulator_identity_unknown");

        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await using var lease = Query(connection, tx, "SELECT pg_try_advisory_xact_lock(471139,69)");
        if (await lease.ExecuteScalarAsync(token) is not true) throw new StartupFault("publisher_still_active");

        var admission = new MarketplaceAdmission(db);
        using var store = new SimulatedStoreClient(port, admission);
        var before = await ReadStoreCheckpoint(store, token, commissioning ? null : expectedStore);
        if (commissioning ? before.ReceivedWrites != 0 : before.StoreId != expectedStore)
            throw new StartupFault("restored_simulator_identity_mismatch");
        using var orders = new SimulatedOrderClient(port, admission, MarketplaceCallKind.Confirmation, before.StoreId);
        var scan = await new OrderDiscovery(db).Discover(Guid.NewGuid(), orders, token);
        var snapshot = await new PublicationWire(store).Read(token, expectedStore: before.StoreId);
        if (scan.Status != "complete" || snapshot.Failure is not null || snapshot.StoreId != before.StoreId ||
            await OpenOrders(connection, tx, scan.Id, token) || await ReadStoreCheckpoint(store, token, before.StoreId) != before)
            throw new StartupFault("restore_marketplace_evidence_incomplete");

        await LockLocal(connection, tx, token);
        var old = await Load(connection, tx, "WHERE state IN ('queued','dispatching') ORDER BY id", token);
        foreach (var intent in old)
        {
            var changed = intent.State == "queued"
                ? intent with { State = "superseded", Reason = "retired_after_restore", RefreshRequested = false }
                : intent with { State = "uncertain", Reason = "dispatch_interrupted_by_restore", RefreshRequested = false };
            await Change(connection, tx, changed, token, note: reason);
        }
        await tx.CommitAsync(token);
        return new { generation, before.StoreId, before.ReceivedWrites, scanId = scan.Id, inventoryDigest = PublicationRules.Digest(snapshot.Listings),
            retired = old.Count(i => i.State == "queued"), interrupted = old.Count(i => i.State == "dispatching"), qualifiedAt = DateTime.UtcNow };
    }
}
