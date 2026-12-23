using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication
{
    internal async Task<PublicationWork> Dispatch(int port, Guid? selected, CancellationToken token)
    {
        if (!TargetIsEnabled(port, out var expectedStore)) return new(selected, "disabled", 3);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var lease = Query(connection, null, "SELECT pg_try_advisory_lock(471139,69)");
        if (await lease.ExecuteScalarAsync(token) is not true) return new(null, "busy", 2);
        try
        {
            var intent = await Select(connection, selected, token);
            if (intent is null) return new(selected, "idle", 3);
            using var simulator = new SimulatedStoreClient(port, new MarketplaceAdmission(db));
            // The operator-pinned identity follows this attempt across each inventory read and the conditional send.
            var wire = new PublicationWire(simulator);
            using var orders = new SimulatedOrderClient(port, new MarketplaceAdmission(db), MarketplaceCallKind.Confirmation, expectedStore);
            if (intent.RefreshRequested && intent.Reason is "inspect_settlement" or "close_settlement")
                return await Settle(connection, intent, simulator, wire, orders, expectedStore, token);
            if (intent.RefreshRequested) return await Review(connection, intent, wire, orders, expectedStore, token);

            var orderScan = await new OrderDiscovery(db).Discover(Guid.NewGuid(), orders, token);
            if (orderScan.Status != "complete")
            {
                var wrongStore = orderScan.Scopes.Any(scope => scope.Reason == "simulator_identity_unverified");
                var reason = wrongStore ? "simulator_identity_unverified" : orderScan.Scopes.Select(scope => scope.Reason).FirstOrDefault(MarketplaceAdmission.Deferred);
                if (reason is null) return new(intent.Id, "order_preflight_deferred", 10);
                var usage = await new MarketplaceAdmission(db).Usage(token);
                await using var tx = await connection.BeginTransactionAsync(token);
                await LockLocal(connection, tx, token);
                var current = await One(connection, tx, intent.Id, token);
                if (current.State == "queued")
                    await Change(connection, tx, current with { State = wrongStore ? "blocked" : current.State, Reason = reason }, token,
                        next: wrongStore ? null : usage.NextOtherEligibleAt ?? DateTime.UtcNow.AddSeconds(3));
                await tx.CommitAsync(token);
                return new(intent.Id, wrongStore ? "blocked" : "order_preflight_deferred", 3);
            }
            var beforeRead = await wire.Read(token, expectedStore: expectedStore);
            if (!TargetIsEnabled(port, out var currentStore) || currentStore != expectedStore) return new(intent.Id, "disabled", 3);
            var prepared = await Prepare(connection, intent, beforeRead, orderScan.Id, token);
            if (prepared.State != "dispatching") return new(prepared.Id, prepared.State, 3);

            int? delta = prepared.Command.Operation switch
            {
                "quantity" => prepared.Command.QuantityDelta,
                "withdraw" when prepared.Before!.Quantity != 0 => -prepared.Before.Quantity,
                _ => null,
            };
            // A dangerous send gets a fresh transport connection. Earlier preflight reads cannot leave a stale pooled socket.
            using var writer = new SimulatedStoreClient(port, new MarketplaceAdmission(db));
            var (outcome, next) = await new PublicationWire(writer).Write(prepared.Command.Operation, prepared.Before, prepared.Desired, delta, expectedStore, token);
            prepared = await RecordOutcome(connection, prepared, outcome, next, token);
            if (!outcome.Sent || outcome.Code == "rejected") return new(prepared.Id, prepared.State, 3);
            var observed = await wire.Read(token, expectedStore: expectedStore);
            var afterOrders = await new OrderDiscovery(db).Discover(Guid.NewGuid(), orders, token);
            try
            {
                return await Finish(connection, prepared, beforeRead, observed, afterOrders, token);
            }
            catch (Exception error) when (error is Fault or PostgresException)
            {
                // A known provider write stays fenced if the local binding or ledger cannot be committed.
                await using var tx = await connection.BeginTransactionAsync(token);
                await LockLocal(connection, tx, token);
                var current = await One(connection, tx, prepared.Id, token);
                await RecordRead(connection, tx, current.Id, "readback", observed, token);
                await Change(connection, tx, current with { State = "uncertain", Reason = "readback_commit_conflict" }, token);
                await tx.CommitAsync(token);
                return new(prepared.Id, "uncertain", 3);
            }
        }
        finally
        {
            await Exec(connection, null, "SELECT pg_advisory_unlock(471139,69)", CancellationToken.None);
        }
    }

    private static bool TargetIsEnabled(int port, out Guid store) => TargetConfigured(out var configured, out store) && configured == port;

    internal static bool TargetConfigured(out int port, out Guid store)
    {
        port = 0;
        store = Guid.Empty;
        try
        {
            var file = Environment.GetEnvironmentVariable("BV_PUBLICATION_CONFIG");
            if (file is null || !Path.IsPathFullyQualified(file) || Path.GetFileName(file) != "publication-simulator.json") return false;
            using var settings = JsonDocument.Parse(File.ReadAllBytes(file));
            var root = settings.RootElement;
            port = root.GetProperty("simulatorPort").GetInt32();
            if (port is < 1024 or > 65535) return false;
            if (!root.GetProperty("storeId").TryGetGuid(out store) || store == Guid.Empty) return false;
            return root.TryGetProperty("generation", out var generation)
                ? RestoreGeneration is not null && generation.GetString() == RestoreGeneration : RestoreGeneration is null;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or JsonException or KeyNotFoundException or
                                  InvalidOperationException or FormatException) { return false; }
    }

    private static async Task<Intent?> Select(NpgsqlConnection connection, Guid? selected, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var stranded = (await Load(connection, tx, "WHERE fenced AND state='dispatching'", token)).SingleOrDefault();
        if (stranded is not null)
            await Change(connection, tx, stranded with { State = "uncertain", Reason = "dispatch_interrupted" }, token);
        var current = (await Load(connection, tx, """
            WHERE ($1::uuid IS NULL OR id=$1) AND (next_eligible_at IS NULL OR next_eligible_at<=clock_timestamp())
              AND (refresh_requested OR state='queued' AND NOT EXISTS(SELECT FROM brickvault.sim_publication_intents WHERE fenced))
            ORDER BY refresh_requested DESC,created_at,id LIMIT 1
            """, token, Nullable(NpgsqlDbType.Uuid, selected))).SingleOrDefault();
        await tx.CommitAsync(token);
        return current;
    }

    private static async Task<Intent> Prepare(NpgsqlConnection connection, Intent intent, PublicationObservation reading,
        Guid orderScan, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var current = await One(connection, tx, intent.Id, token);
        if (current.State != "queued") return current;
        await RecordRead(connection, tx, current.Id, "preflight", reading, token);
        await LotOwnership.LockPublicationOffer(connection, tx, current.Command.OfferId, token);
        var basis = await Basis(connection, tx, current.Command.OfferId, token);
        var before = Selected(reading, basis.Baseline?.InventoryId);
        var problem = reading.Failure;
        if (problem is not null && IsAdmission(problem))
        {
            var deferred = await Change(connection, tx, current with { Reason = problem }, token, next: reading.NextEligibleAt);
            await tx.CommitAsync(token);
            return deferred;
        }
        if (problem is null && PublicationRules.Digest(basis) != PublicationRules.Digest(current.Basis)) problem = "local_evidence_changed";
        if (problem is null && current.Command.Terms?.UnitPriceMinor is not null)
            problem = await Pricing.PriceDispatchProblem(connection, tx, basis.BindingId, current.Id, token);
        if (problem is null && await OpenOrders(connection, tx, orderScan, token)) problem = "received_orders_need_review";
        if (problem is null && before is { ProviderScope: not ("Y" or "S") }) problem = "unsupported_provider_scope";
        if (problem is null && basis.Baseline is { } previous && (before is null || !PublicationRules.MatchesBefore(previous, before)))
            problem = before is null ? "bound_lot_missing" : "remote_lot_changed";
        PublicationListing? target = null;
        if (problem is null)
        {
            try { target = PublicationRules.Target(current.Command, basis, before); }
            catch (Fault) { problem = "publication_target_changed"; }
        }
        if (problem is null && current.Command.Operation == "create")
        {
            var matches = reading.Listings.Where(lot => PublicationRules.SameGroup(lot, target!)).ToArray();
            if (matches.Any(lot => lot.ProviderScope is not ("Y" or "S"))) problem = "create_matching_lot_outside_qualified_scope";
            else if (matches.Any(lot => lot.SetContents == target!.SetContents && lot.Terms.Description == target.Terms.Description))
                problem = "create_matching_lot_exists";
        }
        if (problem is null && current.Command.Operation == "delete" && before?.InventoryId is { } id &&
            await ActiveDemand(connection, tx, id, token)) problem = "active_buyer_demand";
        if (problem is null && target is not null && PublicationRules.Same(target, before)) problem = "no_provider_change";
        var changed = problem is null ? current with { State = "dispatching", Reason = "dispatch_recorded", AttemptId = Guid.NewGuid(),
            Before = before, Desired = target, Fenced = true, Outcome = null } :
            current with { State = "blocked", Reason = problem, Observed = before };
        var saved = await Change(connection, tx, changed, token);
        await tx.CommitAsync(token);
        return saved;
    }

    private static async Task<Intent> RecordOutcome(NpgsqlConnection connection, Intent intent, PublicationOutcome outcome,
        DateTime? next, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var current = await One(connection, tx, intent.Id, token);
        if (current.State != "dispatching" || !current.Fenced || current.AttemptId != intent.AttemptId ||
            current.Revision != intent.Revision) throw Stale();
        var row = current with { Outcome = outcome, Reason = outcome.Code };
        if (!outcome.Sent) row = row with { State = "queued", Fenced = false };
        else if (outcome.Code == "rejected") row = row with { State = "rejected", Fenced = false };
        var updated = await Change(connection, tx, row, token, next: !outcome.Sent ? next : null);
        await tx.CommitAsync(token);
        return updated;
    }

    private static async Task<PublicationWork> Finish(NpgsqlConnection connection, Intent intent, PublicationObservation preflight,
        PublicationObservation reading, OrderDiscoverySweepSummary orders, CancellationToken token)
    {
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var current = await One(connection, tx, intent.Id, token);
        if (!current.Fenced || current.AttemptId != intent.AttemptId || current.Revision != intent.Revision)
            return new(intent.Id, "review_changed", 3);
        await RecordRead(connection, tx, current.Id, "readback", reading, token);
        var outcome = current.Outcome!;
        var id = current.Before?.InventoryId ?? outcome.ReturnedInventoryId;
        var observed = Selected(reading, id);
        var changed = reading.Failure is null && preflight.StoreId.HasValue && reading.StoreId == preflight.StoreId
            ? Differences(preflight.Listings, reading.Listings) : [];
        var exact = reading.Failure is null && preflight.StoreId.HasValue && reading.StoreId == preflight.StoreId &&
            id is not null && changed.SequenceEqual([id]) &&
            (current.Desired is null ? observed is null : PublicationRules.Same(current.Desired with { InventoryId = id }, observed));
        var clean = orders.Status == "complete" && !await OpenOrders(connection, tx, orders.Id, token);
        var bindingStillCurrent = PublicationRules.Digest(await Basis(connection, tx, current.Command.OfferId, token)) ==
                                  PublicationRules.Digest(current.Basis);
        var receiptIdentifies = current.Command.Operation == "delete" || outcome.ReturnedInventoryId == id;
        var newlyCreated = current.Command.Operation != "create" || !preflight.Listings.Any(lot => lot.InventoryId == id);
        var confirmed = exact && outcome.Code == "acknowledged" && clean && bindingStillCurrent && receiptIdentifies && newlyCreated;
        if (confirmed && current.Command.Operation == "create")
        {
            // Ownership, reservations and binding readback must all take
            // allocation before the sweep lock.
            await Exec(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)", token);
            var sweep = await RecordBindingSweep(connection, tx, reading, token);
            await LotOwnership.BindPublication(connection, tx, current.Command.OfferId, sweep, id!, current.AttemptId!.Value, token);
        }
        if (confirmed && current.Command.Operation == "delete")
        {
            if (await ActiveDemand(connection, tx, id!, token)) confirmed = false;
            else await LotOwnership.RetirePublication(connection, tx, current.Command.OfferId, current.Basis.BindingId!.Value, id!, current.AttemptId!.Value, token);
        }
        var convergence = exact && current.Command.Operation is not ("create" or "delete");
        var state = confirmed ? "confirmed" : convergence ? "observed-converged" : "uncertain";
        var reason = confirmed ? "confirmed_by_readback" : convergence ? "outcome_attribution_unverified" :
            reading.Failure ?? (!clean ? "concurrent_order_evidence" : !newlyCreated ? "possible_consolidation" : "unverified_readback");
        await Change(connection, tx, current with { State = state, Reason = reason, Fenced = !confirmed, Observed = observed,
            Affected = changed, RefreshRequested = false }, token);
        await tx.CommitAsync(token);
        return new(current.Id, state, 3);
    }

    private async Task<PublicationWork> Review(NpgsqlConnection connection, Intent row, PublicationWire wire,
        SimulatedOrderClient orderClient, Guid expectedStore, CancellationToken token)
    {
        var reading = await wire.Read(token, expectedStore: expectedStore);
        if (row.Fenced && row.Outcome?.Code == "acknowledged" && reading.Failure is null)
        {
            var before = (await Rows(connection, null, """
                SELECT evidence,store_id FROM brickvault.sim_publication_reads WHERE intent_id=$1 AND purpose='preflight' AND complete
                ORDER BY observed_at DESC,id LIMIT 1
                """, result => new PublicationObservation(Read<PublicationListing[]>(result, 0)!, null, null, Optional<Guid>(result, 1)),
                token, row.Id)).SingleOrDefault();
            if (before is not null && before.StoreId == expectedStore)
            {
                var orders = await new OrderDiscovery(db).Discover(Guid.NewGuid(), orderClient, token);
                return await Finish(connection, row, before, reading, orders, token);
            }
        }
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var current = await One(connection, tx, row.Id, token);
        if (!current.RefreshRequested || row.Revision != current.Revision) return new(row.Id, "review_changed", 3);
        await RecordRead(connection, tx, current.Id, "review", reading, token);
        if (reading.Failure is { } failure)
        {
            await Change(connection, tx, current with { Reason = failure, RefreshRequested = IsAdmission(failure) }, token,
                next: reading.NextEligibleAt);
        }
        else
        {
            var id = current.Before?.InventoryId ?? current.Outcome?.ReturnedInventoryId ?? current.Basis.Baseline?.InventoryId;
            var observed = Selected(reading, id);
            var converged = current.Fenced && observed is not null && current.Desired is not null &&
                current.Command.Operation is not ("create" or "delete") && PublicationRules.Same(current.Desired, observed);
            await Change(connection, tx, current with { RefreshRequested = false, Observed = observed,
                State = converged ? "observed-converged" : current.State,
                Reason = current.Fenced ? "fenced_after_fresh_read" : "review_observation_recorded" }, token);
        }
        await tx.CommitAsync(token);
        return new(row.Id, "review_read", 3);
    }

    private static string[] Differences(IReadOnlyList<PublicationListing> before, IReadOnlyList<PublicationListing> after)
    {
        var old = before.ToDictionary(lot => lot.InventoryId!);
        var current = after.ToDictionary(lot => lot.InventoryId!);
        return old.Keys.Union(current.Keys).Where(id => !PublicationRules.Same(old.GetValueOrDefault(id), current.GetValueOrDefault(id)))
            .Order(StringComparer.Ordinal).ToArray();
    }

    private static bool IsAdmission(string failure) => MarketplaceAdmission.Deferred(failure) || failure == "admission-recovery";

    private static PublicationListing? Selected(PublicationObservation reading, string? inventoryId) => inventoryId is null ? null :
        reading.Listings.SingleOrDefault(lot => lot.InventoryId == inventoryId);

    private static Task RecordRead(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, string purpose,
        PublicationObservation reading, CancellationToken token) => Exec(connection, tx, """
        INSERT INTO brickvault.sim_publication_reads(id,intent_id,purpose,complete,evidence,failure,store_id,received_writes)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8)
        """, token, Guid.NewGuid(), id, purpose, reading.Failure is null, Json(reading.Listings), Nullable(NpgsqlDbType.Text, reading.Failure),
        Nullable(NpgsqlDbType.Uuid, reading.StoreId), Nullable(NpgsqlDbType.Bigint, reading.ReceivedWrites));

    private static async Task<bool> OpenOrders(NpgsqlConnection connection, NpgsqlTransaction tx, Guid scan, CancellationToken token)
    {
        await using var command = Query(connection, tx, $"""
            SELECT EXISTS(SELECT 1 FROM brickvault.sim_order_scan_scopes scope
                CROSS JOIN LATERAL jsonb_array_elements_text(scope.order_ids) incoming(id)
                LEFT JOIN LATERAL (
                    SELECT a.status FROM brickvault.sim_order_read_requests r
                    JOIN brickvault.sim_order_read_attempts a ON a.request_id=r.id
                    WHERE r.order_id=incoming.id::bigint AND a.status IN {OrderRevisions.ReviewDecisionStatuses}
                    ORDER BY r.sequence_no DESC LIMIT 1
                ) decision ON true
                WHERE scope.scan_id=$1 AND (decision.status IS NULL OR decision.status IN ('review','interrupted')
                    OR NOT EXISTS(SELECT 1 FROM brickvault.sim_order_revisions r WHERE r.order_id=incoming.id::bigint)))
            """, scan);
        return await command.ExecuteScalarAsync(token) is true;
    }

    private static async Task<bool> ActiveDemand(NpgsqlConnection connection, NpgsqlTransaction tx, string id, CancellationToken token)
    {
        await using var command = Query(connection, tx, """
            SELECT EXISTS(SELECT 1 FROM brickvault.current_customer_demands WHERE inventory_id=$1 AND state<>'cancelled' AND protected_quantity>0)
            """, long.Parse(id, CultureInfo.InvariantCulture));
        return await command.ExecuteScalarAsync(token) is true;
    }

    private static async Task<Guid> RecordBindingSweep(NpgsqlConnection connection, NpgsqlTransaction tx, PublicationObservation reading,
        CancellationToken token)
    {
        await Exec(connection, tx, "SELECT pg_advisory_xact_lock(471139,63)", token);
        var sweep = Guid.NewGuid();
        await Exec(connection, tx, """
            INSERT INTO brickvault.sim_inventory_sweeps(id,sequence_no)
            SELECT $1,COALESCE(max(sequence_no),0)+1 FROM brickvault.sim_inventory_sweeps
            """, token, sweep);
        foreach (var scope in new[] { "Y", "S" })
        {
            var lots = reading.Listings.Where(lot => lot.ProviderScope == scope)
                .Select(lot => new ObservedInventoryLot(lot.InventoryId!, scope, lot.ItemNumber, lot.ItemType, lot.Condition,
                    lot.Completeness, lot.ColorId, lot.Quantity, lot.Terms.Description!, scope == "S", lot.Terms.StockRoomId,
                    (lot.Terms.UnitPriceMinor!.Value / 100m).ToString("0.00", CultureInfo.InvariantCulture))).ToArray();
            await Exec(connection, tx, "SELECT brickvault.record_sim_inventory_scope($1,$2,'read',NULL,$3)", token, sweep, scope, Json(lots));
        }
        return sweep;
    }
}
