using System.Data;
using System.Globalization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class CustomerDemand(NpgsqlDataSource db)
{
    private const string Source = "bricklink-simulator";
    private const string ReleaseScope = "customer-demand-hold-release";
    private sealed record Demand(Guid Id, long InventoryId, Guid? BindingId, string State, string? Reason, int Quantity,
        int ProtectedQuantity, int Backed, int Revision, Guid? FinishedBinding = null, bool FinishedReserved = false);
    private sealed record DemandPlan(long Lot, int Quantity, int ProtectedQuantity, Guid? BindingId, string State, string? Reason, Demand? Previous, Guid? FinishedBinding = null)
    {
        internal bool ReleasesStock => ReleasesBeforeGrowth(State, Previous?.Backed ?? 0, Quantity);
    }
    private sealed record Allocation(Guid PositionId, int Quantity, int FromOffer);
    private sealed record Supply(CustomerDemandPosition Position, int PurchaseRevision, int Room, bool Verified)
    {
        internal int Available => Math.Max(0, Room);
    }

    private static readonly string[] OpenStatuses = ["PENDING", "UPDATED", "PROCESSING", "READY", "PAID"];
    private static readonly string[] SafeCustodyStatuses = [.. OpenStatuses, "CANCELLED"];
    internal static bool OpenStatus(string status) => OpenStatuses.Contains(status, StringComparer.Ordinal);
    internal static bool SafeCustodyStatus(string status) => SafeCustodyStatuses.Contains(status, StringComparer.Ordinal);

    internal static async Task<bool> ProcessPending(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token)
    {
        await using (var admit = Query(connection, tx, "SELECT pg_try_advisory_xact_lock(471139,65)"))
            if (await admit.ExecuteScalarAsync(token) is not true) return false;
        var pending = (await Rows(connection, tx, """
            WITH latest AS (
                SELECT DISTINCT ON (order_id) order_id,revision,observed_at FROM brickvault.sim_order_revisions ORDER BY order_id,revision DESC
            )
            SELECT l.order_id,l.revision FROM latest l
            WHERE NOT EXISTS (SELECT 1 FROM brickvault.sim_customer_demand_frontiers f
                WHERE f.order_id=l.order_id AND f.revision=l.revision)
            ORDER BY l.observed_at,l.order_id LIMIT 1
            """, row => (Id: row.GetInt64(0), Revision: row.GetInt32(1)), token)).SingleOrDefault();
        if (pending.Id == 0) return false;
        var order = (await OrderRevisions.Revision(connection, tx, pending.Id, pending.Revision, token))!;
        await Reconcile(connection, tx, pending.Id, order, token, await Trusted(connection, tx, pending.Id, token));
        return true;
    }

    internal static async Task Reconcile(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, OrderRevision order,
        CancellationToken token, bool trusted = true)
    {
        await Lock(connection, tx, orderId, order.Revision, token);
        if (trusted)
        {
            await using var physical = Query(connection, tx, "SELECT brickvault.reconcile_fulfillment_custody($1,$2)", orderId, order.Revision);
            await physical.ExecuteNonQueryAsync(token);
        }
        var current = (await Demands(connection, tx, orderId, token)).ToDictionary(line => line.InventoryId);
        var firstUncertain = await FirstUncertainRevision(connection, tx, orderId, order.Revision, token);
        // The separate opening claim remains protected across amendments and
        // cancellations. Do not reserve a replacement receipt line automatically.
        var custodyUncertain = firstUncertain.HasValue ||
            await OpeningReservations.Protected(connection, tx, orderId, token);
        var locallyShipped = trusted && !custodyUncertain && order.Status=="SHIPPED";
        var ownership = trusted && !custodyUncertain && OpenStatus(order.Status)
            ? (await LotOwnership.OrderLines(connection, tx, orderId, order, order.Lines, token, useSavedResolution: false))
                .ToDictionary(line => line.InventoryId)
            : [];
        var history = !trusted || custodyUncertain || (!locallyShipped && !OpenStatus(order.Status) && order.Status != "CANCELLED")
            ? await HistoricalLines(connection, tx, orderId, order.Revision, HistoryStart(order.Revision, firstUncertain), token) : [];
        var plans = new List<DemandPlan>();
        foreach (var incoming in order.Lines)
        {
            var inventoryId = long.Parse(incoming.InventoryId, CultureInfo.InvariantCulture);
            var previous=current.GetValueOrDefault(inventoryId);
            // Handoff already consumed the stock. Keep the original commitment and let its
            // recorded shipment cover it; a later increase can reserve only the remainder.
            if(locallyShipped && previous is {State:"active"} && previous.Quantity==incoming.Quantity &&
                (previous.BindingId.HasValue || (previous.FinishedBinding.HasValue &&
                    (await FulfillmentCoverage(connection,tx,orderId,inventoryId,token)).Shipped >= incoming.Quantity)))
                plans.Add(new(inventoryId,incoming.Quantity,incoming.Quantity,previous.BindingId,"active",null,previous,previous.FinishedBinding));
            else
                plans.Add(Plan(inventoryId, incoming.Quantity, previous,
                    ownership.GetValueOrDefault(incoming.InventoryId), history.GetValueOrDefault(inventoryId), order.Status, trusted, custodyUncertain));
        }
        var present = plans.Select(plan => plan.Lot).ToHashSet();
        foreach (var missing in current.Keys.Concat(history.Keys).Distinct().Where(id => !present.Contains(id)))
        {
            var previous = current.GetValueOrDefault(missing);
            var historicalQuantity = history.GetValueOrDefault(missing);
            if (CarryMissingLine(previous?.State, historicalQuantity))
                plans.Add(Plan(missing, 0, previous, null, historicalQuantity, order.Status, trusted, custodyUncertain));
        }

        if (trusted && !custodyUncertain && OpenStatus(order.Status))
            await MatchFinished(connection, tx, orderId, order, plans, token);

        await RetainPickedClaims(connection, tx, orderId, plans, token);

        // Freeze all definite capacity releases before reserving new or increased lines on shared positions.
        foreach (var plan in plans.OrderByDescending(plan => plan.ReleasesStock).ThenBy(plan => plan.Lot))
            await Change(connection, tx, orderId, order.Revision, plan, token);

        foreach (var plan in plans.Where(p => p.State == "cancelled" && p.Previous?.FinishedReserved == true))
            await ReassignFinished(connection, tx, plan.Previous!.FinishedBinding!.Value, token);

        var released = plans.Where(plan => plan.ReleasesStock).Select(plan => plan.Previous!.Id).ToArray();
        if (released.Length > 0) await ReassignFreedStock(connection, tx, orderId, released, token);

        await using var frontier = Query(connection, tx, """
            INSERT INTO brickvault.sim_customer_demand_frontiers(order_id,revision) VALUES ($1,$2) ON CONFLICT DO NOTHING
            """, orderId, order.Revision);
        await frontier.ExecuteNonQueryAsync(token);
    }

    private static DemandPlan Plan(long inventoryId, int quantity, Demand? previous, OrderLotOwnershipLine? ownership,
        int historicalQuantity, string providerStatus, bool trusted, bool custodyUncertain)
    {
        if (providerStatus == "CANCELLED") quantity = 0;
        if (CanClear(providerStatus, quantity, trusted, custodyUncertain))
            return new(inventoryId, 0, 0, previous?.BindingId, "cancelled", null, previous);
        var reason = !trusted ? "order_read_unverified" : custodyUncertain || !OpenStatus(providerStatus) ? "order_status_unverified" : ownership?.Reason;
        var binding = ownership?.Binding;
        if (reason is "insufficient_backing" or "unverified_backing") reason = null;
        if (binding is null || reason is not null || (previous?.BindingId is Guid bound && bound != binding.Id))
            return new(inventoryId, quantity, previous?.ProtectedQuantity ?? historicalQuantity, previous?.BindingId, "review",
                reason ?? "order_lot_unverified", previous);
        return new(inventoryId, quantity, quantity, binding.Id, "active", null, previous);
    }

    private static async Task Change(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int revision, DemandPlan plan,
        CancellationToken token, HashSet<Guid>? freedPositions = null)
    {
        if (plan.State != "cancelled" && (plan.FinishedBinding ?? plan.Previous?.FinishedBinding) is Guid finished)
        {
            await SaveFinished(connection, tx, orderId, revision, plan, finished, token);
            return;
        }
        var existing = plan.Previous is null ? [] : await Allocations(connection, tx, plan.Previous.Id, token);
        if (plan.State != "active" || plan.BindingId is not Guid bindingId)
        {
            await Append(connection, tx, orderId, revision, plan.Lot, plan.BindingId, plan.State, plan.Reason, plan.Quantity,
                plan.ProtectedQuantity, plan.State == "cancelled" ? [] : existing, token);
            return;
        }
        var coverage = await FulfillmentCoverage(connection, tx, orderId, plan.Lot, token);
        var remaining = Math.Max(0, plan.Quantity - coverage.Active - coverage.Shipped);
        var allocations = new Dictionary<Guid, Allocation>();
        foreach (var earlier in existing)
        {
            var retain = Math.Min(earlier.Quantity, remaining);
            if (retain > 0) allocations.Add(earlier.PositionId, earlier with { Quantity = retain, FromOffer = Math.Min(earlier.FromOffer, retain) });
            remaining -= retain;
        }
        if (remaining > 0)
        {
            var supplies = (await SupplyBalances(connection, tx, orderId, plan.Lot, bindingId, token))
                .Where(supply => supply.Verified && supply.Available > 0 &&
                    (freedPositions is null || freedPositions.Contains(supply.Position.PositionId))).ToList();
            foreach (var (index, added, converted) in AllocateAcrossSources(remaining,
                supplies.Select(supply => (supply.Available, supply.Position.OfferBackedQuantity)).ToArray()))
            {
                AddAllocation(allocations, supplies[index], added, converted);
            }
        }
        if (freedPositions is not null && allocations.Values.Sum(a => a.Quantity) == plan.Previous!.Backed) return;
        await Append(connection, tx, orderId, revision, plan.Lot, bindingId, "active", null, plan.Quantity, plan.ProtectedQuantity,
            allocations.Values, token);
    }

    internal async Task<CustomerDemandPage> Get(string orderId, CancellationToken token, bool projectHolds = false, int finishedBuyers = 0)
    {
        if (!OrderRevisions.ParseOrderId(orderId, out var id)) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var order = await OrderRevisions.Revision(connection, tx, id, null, token) ??
            throw new Fault(404, "unknown_order_revision", "No accepted order revision exists for this order.");
        var demands = await Demands(connection, tx, id, token);
        var trusted = OpenStatus(order.Status) && await Trusted(connection, tx, id, token);
        var currentInventory = order.Lines.Select(line => line.InventoryId).ToHashSet();
        var missing = demands.Select(demand => DecimalId(demand.InventoryId)).Where(lot => !currentInventory.Contains(lot)).ToArray();
        Dictionary<string, int> historicRevisions = missing.Length == 0
            ? [] : await LatestLineRevisions(connection, tx, id, order.Revision, missing, token);
        var lines = new List<CustomerDemandLine>();
        foreach (var demand in demands)
        {
            var lot = DecimalId(demand.InventoryId);
            int? sourceLineRevision = currentInventory.Contains(lot) ? order.Revision
                : historicRevisions.TryGetValue(lot, out var historic) ? historic : null;
            lines.Add(await ReadLine(connection, tx, id, order, demand, sourceLineRevision, trusted, token, projectHolds));
        }
        if ((finishedBuyers == 0 && lines.Any(l => l.Finished is not null)) ||
            (finishedBuyers < 2 && lines.Any(l => l.Finished?.ToteCode is not null)) ||
            (finishedBuyers < 3 && lines.Any(l => l.Finished?.ParcelLabel is not null))) throw FinishedBuyer.Upgrade();
        var seen = demands.Select(demand => DecimalId(demand.InventoryId)).ToHashSet();
        lines.AddRange(order.Lines.Where(line => !seen.Contains(line.InventoryId)).Select(line =>
            new CustomerDemandLine(line.InventoryId, order.Revision, line.Quantity, "review", "demand_intake_pending", null, null,
                0, 0, line.Quantity, [], null, null, null, null)));
        return new(Source, orderId, order.Revision, order.Status, lines,
            await OpeningReservations.Protection(connection, tx, id, token));
    }

    internal async Task<Receipt> ReleaseHold(ReleaseCustomerDemandHoldCommand command, Guid correlation, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.HoldId == Guid.Empty || command.Revision < 1 || command.Quantity is < 1 or > 1_000_000 ||
            !LotOwnershipRules.IsToken(command.SelectionToken) || !LotOwnershipRules.IsReason(command.Reason) ||
            !OrderRevisions.ParseOrderId(command.OrderId, out var orderId) || !OrderRevisions.ParseOrderId(command.InventoryId, out var inventoryId)) throw Invalid();
        var digest = LotOwnershipRules.Digest(ReleaseScope, command);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;
        await using (var orderLock = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,65)"))
            await orderLock.ExecuteNonQueryAsync(token);
        var order = await OrderRevisions.Revision(connection, tx, orderId, null, token);
        if (order?.Revision != command.Revision || !OpenStatus(order.Status) || !await Trusted(connection, tx, orderId, token)) throw Stale();
        await Lock(connection, tx, orderId, command.Revision, token);
        if (await OpeningReservations.Protected(connection, tx, orderId, token)) throw Stale();
        var demand = (await Demands(connection, tx, orderId, token)).SingleOrDefault(line => line.InventoryId == inventoryId);
        if (demand?.BindingId is not Guid bindingId || demand.State != "active" || demand.Revision != order.Revision) throw Stale();
        var orderLine = order.Lines.Single(line => line.InventoryId == command.InventoryId);
        var identity = (await LotOwnership.OrderLines(connection, tx, orderId, order, [orderLine], token, useSavedResolution: false)).Single();
        if (identity.Binding?.Id != bindingId || identity.Reason is not (null or "unverified_backing" or "insufficient_backing")) throw Stale();
        // Purchase locks are already held. Use the same lock order as a new linked hold.
        // The selected plan cannot be renamed between verifying the choice and releasing its pieces.
        await using (var projectLock = Query(connection, tx, """
            SELECT pg_advisory_xact_lock(8503,hashtext(project_id::text))
            FROM brickvault.stock_build_holds WHERE id=$1 AND project_id IS NOT NULL
            """, command.HoldId))
            await projectLock.ExecuteNonQueryAsync(token);
        var view = await ReadLine(connection, tx, orderId, order, demand, order.Revision, true, token);
        if (view.SelectionToken != command.SelectionToken) throw Stale();

        var sources = await Supplies(connection, tx, orderId, inventoryId, bindingId, token);
        var chosen = sources.SingleOrDefault(source => source.Position.ProjectHolds.Any(hold => hold.Id == command.HoldId));
        var hold = chosen?.Position.ProjectHolds.SingleOrDefault(hold => hold.Id == command.HoldId);
        if (chosen is null || !chosen.Verified || hold is null || hold.RemainingQuantity < command.Quantity || view.ShortfallQuantity == 0 ||
            MinimumRelease(chosen.Room, hold.RemainingQuantity) is not int minimum || command.Quantity < minimum) throw Blocked();
        // An older reader may have a valid line token for a different, standalone hold.
        // A linked release requires the exact project the operator reviewed, including its current revision.
        if (command.ReviewedProject != (hold.Project is { } project ? new BuildProjectLink(project.Id, project.CurrentRevision) : null))
            throw Stale();
        var releaseId = Guid.NewGuid();
        await using (var release = Query(connection, tx, """
            INSERT INTO brickvault.stock_build_hold_releases(id,command_id,purchase_id,expected_purchase_revision,quantity,reason,
                hold_id,shortage_id,expected_observation_id) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
            """, releaseId, command.CommandId, chosen.Position.PurchaseId, chosen.PurchaseRevision, command.Quantity, command.Reason,
            command.HoldId, Nullable(NpgsqlDbType.Uuid, chosen.Position.ShortageId), Nullable(NpgsqlDbType.Uuid, chosen.Position.ObservationId)))
            await release.ExecuteNonQueryAsync(token);

        var adjusted = (await SupplyBalances(connection, tx, orderId, inventoryId, bindingId, token))
            .Single(source => source.Position.PositionId == chosen.Position.PositionId);
        var allocated = AllocateReleased(view.ShortfallQuantity, command.Quantity, adjusted.Available);
        if (allocated <= 0) throw Blocked();
        var allocations = (await Allocations(connection, tx, demand.Id, token)).ToDictionary(line => line.PositionId);
        AddAllocation(allocations, adjusted, allocated, Math.Min(allocated, adjusted.Position.OfferBackedQuantity));
        await Append(connection, tx, orderId, order.Revision, inventoryId, bindingId, "active", null, demand.Quantity,
            demand.ProtectedQuantity, allocations.Values, token, command.CommandId, releaseId);
        var receipt = new Receipt(command.CommandId, releaseId, checked(chosen.PurchaseRevision + 1), "hold-release", correlation);
        await CommandJournal.Append(connection, tx, receipt, digest, "record-receiving", token);
        await tx.CommitAsync(token);
        return receipt;
    }

    private static void AddAllocation(Dictionary<Guid, Allocation> allocations, Supply source, int quantity, int converted)
    {
        var position = source.Position;
        var existing = allocations.GetValueOrDefault(position.PositionId) ?? new(position.PositionId, 0, 0);
        allocations[position.PositionId] = existing with { Quantity = existing.Quantity + quantity,
            FromOffer = existing.FromOffer + converted };
    }

    internal static IEnumerable<(int Index, int Quantity, int Converted)> AllocateAcrossSources(int quantity,
        IReadOnlyList<(int Capacity, int SellerBacking)> source)
    {
        var consumed = new int[source.Count];
        for (var i = 0; i < source.Count && quantity > 0; i++)
        {
            var take = Math.Min(quantity, Math.Min(source[i].Capacity, source[i].SellerBacking));
            if (take == 0) continue;
            consumed[i] = take;
            quantity -= take;
            yield return (i, take, take);
        }
        for (var i = 0; i < source.Count && quantity > 0; i++)
        {
            var take = Math.Min(quantity, source[i].Capacity - consumed[i]);
            if (take == 0) continue;
            quantity -= take;
            yield return (i, take, 0);
        }
    }

    internal static async Task Lock(NpgsqlConnection connection, NpgsqlTransaction tx, long orderId, int revision, CancellationToken token)
    {
        await using (var allocationLock = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)"))
            await allocationLock.ExecuteNonQueryAsync(token);
        await using var cmd = Query(connection, tx, "SELECT brickvault.lock_sim_customer_demand_sources($1,$2)",
            orderId, revision);
        await cmd.ExecuteNonQueryAsync(token);
    }

    private static string DecimalId(long id) => id.ToString(CultureInfo.InvariantCulture);
    private static int CapacityRoom(int physical, int? witnessed, int buyer, int otherOffers, int quarantined, int held) =>
        Math.Min(physical, witnessed ?? physical) - buyer - otherOffers - quarantined - held;
    internal static int AdditionalCapacity(int physical, int? witnessed, int buyer, int otherOffers, int quarantined, int held) =>
        Math.Max(0, CapacityRoom(physical, witnessed, buyer, otherOffers, quarantined, held));
    internal static int? MinimumRelease(int room, int held) => Math.Max(1, 1 - room) <= held ? Math.Max(1, 1 - room) : null;
    internal static int AllocateReleased(int shortfall, int released, int capacity) => Math.Min(shortfall, Math.Min(released, capacity));
    internal static bool ReleasesBeforeGrowth(string state, int previouslyBacked, int quantity) =>
        state == "cancelled" || (state == "active" && previouslyBacked > quantity);
    internal static bool CanClear(string status, int quantity, bool trusted, bool custodyUncertain) =>
        trusted && !custodyUncertain && (status == "CANCELLED" || (OpenStatus(status) && quantity == 0));
    internal static int HistoryStart(int revision, int? firstUncertain) => Math.Max(1, (firstUncertain ?? revision) - 1);
    internal static bool CarryMissingLine(string? previousState, int historicalQuantity) => previousState != "cancelled" || historicalQuantity > 0;
    private static Fault Stale() => new(409, "customer_demand_stale", "Reload the current buyer commitment and named hold before confirming.");
    private static Fault Blocked() => new(409, "customer_demand_release_blocked", "Choose an existing hold and a quantity that can contribute to this buyer's shortfall.");
    private static Fault Invalid() => new(400, "invalid_customer_demand", "Choose a current buyer line, named hold and exact release quantity.");
}
