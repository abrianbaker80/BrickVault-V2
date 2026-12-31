using System.Data;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectOpeningStockRow(FinancialOpeningPosition Position, bool Archived, bool DemandReview,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectOpeningReservationProof? ReservationProof = null);
internal sealed record ProjectOpeningStock(Guid ProjectId, int ProjectRevision, Guid CatalogId, int CatalogRevision,
    DateTime AsOf, bool Complete, long MatchingPositions, IReadOnlyList<ProjectOpeningStockRow> Rows, Guid? NextAfter);

internal sealed partial class BuildProjects
{
    public async Task<ProjectOpeningStock> OpeningStock(Guid projectId, int projectRevision, Guid catalogId,
        int catalogRevision, Guid? after, CancellationToken token, bool includeReservations = false)
    {
        if (projectId == Guid.Empty || catalogId == Guid.Empty || projectRevision < 1 || catalogRevision < 1 || after == Guid.Empty)
            throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var plans = await Rows(connection, tx, """
            SELECT revision,archived OR build_status IS NOT DISTINCT FROM 'completed',
                   EXISTS (SELECT FROM jsonb_array_elements(lines) line
                           WHERE line#>>'{catalog,id}'=$2::uuid::text AND line#>>'{catalog,revision}'=$3::integer::text),
                   EXISTS (SELECT FROM brickvault.catalog c WHERE c.id=$2 AND c.revision=$3 AND c.integration_eligible)
            FROM brickvault.build_project_revisions WHERE project_id=$1 ORDER BY revision DESC LIMIT 1
            """, r => (Revision: r.GetInt32(0), Closed: r.GetBoolean(1), SavedLine: r.GetBoolean(2), Current: r.GetBoolean(3)),
            token, projectId, catalogId, catalogRevision);
        if (plans.Count == 0) throw new Fault(404, "invalid_reference", "Choose a saved build project.");
        var plan = plans[0];
        if (plan.Revision != projectRevision || plan.Closed || !plan.Current || !plan.SavedLine)
            throw new Fault(409, "revision_conflict", "Refresh the open project and choose a current saved requirement.");

        const int pageSize = 25;
        var positions = new List<FinancialOpeningPosition>(pageSize);
        long matching = 0;
        bool more = false;
        await foreach (var row in OpeningValuation.Read(connection, tx, token, catalogId: catalogId, catalogRevision: catalogRevision))
        {
            var p = row.Position;
            if (p.BinQuantity == 0) continue;
            matching++;
            if (after.HasValue && p.PositionId.CompareTo(after.Value) <= 0) continue;
            if (positions.Count < pageSize) positions.Add(p);
            else more = true;
        }

        List<ProjectOpeningStockRow> result = [];
        if (positions.Count > 0)
        {
            var flags = await OpeningReviewFlags(connection, tx, positions, token);
            var candidates = positions.Where(p => includeReservations && p.UnclaimedQuantity > 0 && !p.CountShortageOpen &&
                !flags.ArchivedBins.Contains(p.LocationId) && !flags.DemandListings.Contains(p.InventoryId))
                .Select(p => p.PositionId).ToArray();
            Dictionary<(Guid, Guid), ProjectOpeningReservationProof> proofs = [];
            if (candidates.Length > 0)
            {
                var eligible = await Rows(connection, tx, """
                    SELECT run_id,position_id,review_token,expires_at FROM brickvault.project_opening_eligibility
                    WHERE position_id=ANY($1) AND expires_at>statement_timestamp()
                    """, r => (Key: (r.GetGuid(0),r.GetGuid(1)), Proof: new ProjectOpeningReservationProof(
                        r.GetString(2), r.GetDateTime(3))), token, candidates);
                foreach (var proof in eligible)
                    if (!proofs.TryAdd(proof.Key, proof.Proof)) throw OpeningValuation.Incomplete();
            }
            foreach (var position in positions)
                result.Add(new(position, flags.ArchivedBins.Contains(position.LocationId), flags.DemandListings.Contains(position.InventoryId),
                    proofs.GetValueOrDefault((position.RunId, position.PositionId))));
        }
        await tx.CommitAsync(token);
        return new(projectId, projectRevision, catalogId, catalogRevision, asOf, true, matching, result,
            more ? positions[^1].PositionId : null);
    }

    private static async Task<(HashSet<Guid> ArchivedBins, HashSet<string> DemandListings)> OpeningReviewFlags(
        NpgsqlConnection connection, NpgsqlTransaction tx, List<FinancialOpeningPosition> positions, CancellationToken token)
    {
        var bins = await Rows(connection, tx, """
            SELECT DISTINCT location_id FROM brickvault.location_registry_events WHERE kind='archived' AND location_id=ANY($1)
            """, r => r.GetGuid(0), token, (object)positions.Select(p => p.LocationId).Distinct().ToArray());
        // A reviewed opening order can have no receipt binding even after its exact opening claim is protected.
        // Compare all claims for the listing/order, including splits outside this page, against its current revision.
        var listings = await Rows(connection, tx, """
            WITH demand AS MATERIALIZED (
                SELECT * FROM brickvault.current_customer_demands WHERE state='review' AND inventory_id::text=ANY($1)
            ), protected AS (
                SELECT s.listing,s.remote_order,s.order_revision,sum(s.reserved) AS quantity,
                       bool_and(s.ready IS TRUE AND proof.matched IS TRUE AND s.in_bin=s.reserved
                                AND s.loose=0 AND s.packed=0 AND s.shipped=0) AS proven
                FROM brickvault.opening_pack_sources s
                LEFT JOIN brickvault.opening_demand_proof proof USING(run_id,claim_id,position_id,order_id)
                WHERE s.listing=ANY($1) AND s.reserved>0
                GROUP BY s.listing,s.remote_order,s.order_revision
                UNION ALL
                SELECT listing,remote_order,order_revision,quantity,true FROM brickvault.opening_reservations
                WHERE listing=ANY($1)
            )
            -- A changed or removed order line cannot erase an existing claim.
            -- New hints and unfinished reads supersede the last accepted snapshot.
            SELECT DISTINCT coalesce(d.inventory_id::text,p.listing) FROM demand d
            FULL JOIN protected p ON p.remote_order=d.order_id AND p.listing=d.inventory_id::text
            LEFT JOIN LATERAL (
                SELECT req.started_at,a.status,a.revision
                FROM brickvault.sim_order_read_requests req
                LEFT JOIN brickvault.sim_order_read_attempts a ON a.request_id=req.id
                WHERE req.order_id=d.order_id ORDER BY req.sequence_no DESC LIMIT 1
            ) recent ON true
            WHERE (d.reason='no_historical_binding' AND d.binding_id IS NULL AND d.protected_quantity=0
                   AND p.proven AND p.order_revision=d.revision AND p.quantity=d.required_quantity
                   AND recent.status IN ('accepted','unchanged') AND recent.revision=d.revision
                   AND NOT EXISTS (SELECT FROM brickvault.sim_order_collection_hints h
                                   WHERE h.order_id=d.order_id AND h.recorded_at>recent.started_at)) IS NOT TRUE
            """, r => r.GetString(0), token, (object)positions.Select(p => p.InventoryId).Distinct().ToArray());
        return (bins.ToHashSet(), listings.ToHashSet(StringComparer.Ordinal));
    }
}
