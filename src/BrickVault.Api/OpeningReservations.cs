using System.Globalization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record OpeningReservationCommand(Guid CommandId, string OrderId, string InventoryId,
    Guid PositionId, int Quantity, string ReviewToken);

internal sealed record OpeningProtection(Guid CommandId, string InventoryId, Guid PositionId, Guid LocationId,
    string BinCode, int Quantity, int OrderRevision, DateTime RecordedAt);

internal sealed record OpeningReservationChoice(string OrderId, string InventoryId, Guid PositionId,
    int Quantity, string ReviewToken);

internal sealed class OpeningReservations(NpgsqlDataSource db)
{
    private const string Kind = "fulfillment-opening-reservation";
    private sealed record Evidence(Guid RunId, Guid PositionId, Guid LocationId, int LocationRevision,
        int CountRevision, int MovementVersion, int PriorUnclaimed, Guid FirstScanId, Guid ScanId,
        Guid FirstSweepId, Guid SweepId, Guid RequestId);
    private sealed record Candidate(OpeningReservationChoice Choice, Evidence Basis);

    internal static async Task<OpeningProtection?> Protection(NpgsqlConnection c, NpgsqlTransaction tx,
        long order, CancellationToken ct) =>
        (await Rows(c, tx, """
            SELECT r.command_id,r.listing,r.position_id,r.location_id,l.code,r.quantity,r.order_revision,r.recorded_at
            FROM brickvault.opening_reservations r JOIN brickvault.locations l ON l.id=r.location_id
            WHERE r.remote_order=$1
            """, r => new OpeningProtection(r.GetGuid(0),r.GetString(1),r.GetGuid(2),r.GetGuid(3),
                r.GetString(4),r.GetInt32(5),r.GetInt32(6),r.GetDateTime(7)), ct, order)).SingleOrDefault();

    internal static async Task<bool> Protected(NpgsqlConnection c, NpgsqlTransaction tx, long order, CancellationToken ct)
    {
        await using var query = Query(c, tx, "SELECT 1 FROM brickvault.opening_reservations WHERE remote_order=$1", order);
        return await query.ExecuteScalarAsync(ct) is not null;
    }

    internal static async Task<IReadOnlyList<OpeningReservationChoice>> Choices(NpgsqlConnection c,
        NpgsqlTransaction tx, long order, IReadOnlyList<OpeningDemandReview> reviews, CancellationToken ct) =>
        (await Candidates(c, tx, order, reviews, ct)).Select(candidate => candidate.Choice).ToList();

    private static async Task<List<Candidate>> Candidates(NpgsqlConnection c, NpgsqlTransaction tx,
        long order, IReadOnlyList<OpeningDemandReview> reviews, CancellationToken ct)
    {
        if (reviews.Count != 1) return [];
        var review = reviews[0];
        var number = order.ToString(CultureInfo.InvariantCulture);
        var buyer = review.Orders.SingleOrDefault(row => row.OrderId == number);
        if (review.Blockers.Count != 0 || review.Shortfall != 0 ||
            buyer is not { Revision: 1, ProtectedQuantity: 0, IncrementalQuantity: > 0 } ||
            buyer.RequestedQuantity is not int quantity || quantity != review.IncrementalQuantity ||
            !review.Positions.Any(p => p.UnclaimedQuantity >= quantity)) return [];

        // Arithmetic alone is not authority. Require two full passes, even
        // when the latest known buyer lines appear to fit without conflict.
        var evidence = await Rows(c, tx, """
            SELECT s.run_id,s.position_id,s.location_id,b.location_revision,b.revision,b.movement_version,
                   p.unclaimed_units,e.first_scan_id,e.scan_id,e.first_sweep_id,e.sweep_id,e.request_id
            FROM brickvault.opening_reservation_evidence e
            JOIN brickvault.opening_stock_scopes s USING (listing)
            JOIN brickvault.opening_count_state b USING (run_id,position_id,location_id)
            JOIN brickvault.financial_opening_inventory p USING (run_id,position_id,location_id,listing)
            WHERE e.remote_order=$1 AND e.order_revision=1 AND e.listing=$2 AND e.quantity=$3
              AND p.unclaimed_units>=$3 AND b.open_shortage_id IS NULL
              AND b.customer_movement_version=0 AND b.ledger_quantity=s.quantity
              AND NOT EXISTS (SELECT FROM brickvault.opening_reservations v WHERE v.remote_order=e.remote_order)
              AND NOT EXISTS (SELECT FROM brickvault.recount_task_states t
                  WHERE t.position_id=s.position_id AND t.observation_id IS NULL AND NOT t.depleted)
              AND ((b.revision=0 AND b.movement_version=0) OR EXISTS (
                  SELECT FROM brickvault.opening_count_history h
                  WHERE (h.run_id,h.position_id,h.revision)=(b.run_id,b.position_id,b.revision)
                    AND h.location_revision=b.location_revision AND h.movement_version=b.movement_version
                    AND (h.action='close' OR h.counted_quantity=b.ledger_quantity)))
            ORDER BY s.position_id
            """, r => new Evidence(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetInt32(3),r.GetInt32(4),r.GetInt32(5),
                r.GetInt32(6),r.GetGuid(7),r.GetGuid(8),r.GetGuid(9),r.GetGuid(10),r.GetGuid(11)), ct,
            order, review.InventoryId, quantity);
        List<Candidate> choices = [];
        foreach (var basis in evidence)
        {
            if (!review.Positions.Any(p => p.PositionId == basis.PositionId && p.LocationId == basis.LocationId &&
                p.UnclaimedQuantity == basis.PriorUnclaimed && p.Blockers.Count == 0)) continue;
            var digest = LotOwnershipRules.Digest(Kind + "-review", new { number, review, basis });
            choices.Add(new(new(number, review.InventoryId, basis.PositionId, quantity, Convert.ToHexString(digest)), basis));
        }
        return choices;
    }

    private static Fault Stale() => new(409, "opening_reservation_stale",
        "This stock or order review has changed. Refresh the order and check both collection passes before reserving.");

    public async Task<Receipt> Save(OpeningReservationCommand cmd, Guid correlation, CancellationToken ct)
    {
        if (cmd.CommandId == Guid.Empty || cmd.PositionId == Guid.Empty || cmd.Quantity < 1 ||
            !OrderRevisions.ParseOrderId(cmd.OrderId, out var order) ||
            !OrderRevisions.ParseOrderId(cmd.InventoryId, out _) || !LotOwnershipRules.IsToken(cmd.ReviewToken))
            throw new Fault(400, "invalid_opening_reservation", "Select the reviewed order and an eligible opening position.");
        var digest = LotOwnershipRules.Digest(Kind, cmd);
        await using var c = await db.OpenConnectionAsync(ct);
        await using var tx = await c.BeginTransactionAsync(ct);
        await Migration.CheckWithin(c, tx, ct);
        if (await CommandJournal.Replay(c, tx, cmd.CommandId, digest, ct) is { } saved) return saved;

        // Take the admission lock before discovery, intake, allocation and
        // inventory collection. Re-read committed facts after any lock wait.
        await using (var guard = Query(c, tx, """
            SELECT pg_advisory_xact_lock_shared(471139,145);
            SELECT pg_advisory_xact_lock(471139,64);
            SELECT pg_advisory_xact_lock(471139,65);
            SELECT pg_advisory_xact_lock(471139,66);
            SELECT pg_advisory_xact_lock(471139,63)
            """))
            await guard.ExecuteNonQueryAsync(ct);
        // A sibling bin or catalog change can invalidate the shared review.
        // Pin the entire listing in a stable order before comparing its facts.
        await using (var bins = Query(c, tx, """
            SELECT l.id FROM brickvault.locations l WHERE l.id IN (
                SELECT location_id FROM brickvault.opening_stock_scopes WHERE listing=$1)
            ORDER BY l.id FOR SHARE
            """, cmd.InventoryId))
            await bins.ExecuteNonQueryAsync(ct);
        await using (var catalog = Query(c, tx, """
            SELECT c.id FROM brickvault.catalog c WHERE c.id IN (
                SELECT catalog_id FROM brickvault.opening_stock_scopes WHERE listing=$1)
            ORDER BY c.id FOR SHARE
            """, cmd.InventoryId))
            await catalog.ExecuteNonQueryAsync(ct);
        var revision = await OrderRevisions.Revision(c, tx, order, null, ct);
        if (revision is not { Revision: 1, UniqueCount: 1 } || revision.Lines.Single().InventoryId != cmd.InventoryId)
            throw Stale();
        var reviews = await OpeningDemandReviews.Read(c, tx, revision, [], ct);
        var expected = new OpeningReservationChoice(cmd.OrderId,cmd.InventoryId,cmd.PositionId,cmd.Quantity,cmd.ReviewToken);
        var basis = (await Candidates(c, tx, order, reviews, ct)).SingleOrDefault(x => x.Choice == expected)?.Basis;
        if (basis is null) throw Stale();
        var receipt = new Receipt(cmd.CommandId,cmd.CommandId,1,Kind,correlation);
        try
        {
            await using var post = Query(c, tx, """
                SELECT brickvault.post_opening_reservation($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
                """, cmd.CommandId,basis.RunId,basis.PositionId,basis.LocationId,cmd.InventoryId,order,revision.Revision,
                cmd.Quantity,basis.LocationRevision,basis.CountRevision,basis.MovementVersion,basis.PriorUnclaimed,
                basis.FirstScanId,basis.ScanId,basis.FirstSweepId,basis.SweepId,basis.RequestId);
            await post.ExecuteNonQueryAsync(ct);
            await CommandJournal.Append(c, tx, receipt, digest, null, ct);
            await tx.CommitAsync(ct);
            return receipt;
        }
        catch (PostgresException e) when (e.ConstraintName is "opening_reservation_stale" or
            "opening_reservation_invalid" or "opening_reservation_protected")
        {
            throw Stale();
        }
    }
}
