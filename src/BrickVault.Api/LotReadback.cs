using System.Data;
using System.Globalization;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record LotReadbackExpected(int InitialQuantity, int BackedQuantity, int? Quantity, string Scope,
    string? StockRoomId, string Description, string Currency, int UnitPriceMinor, bool PriceScaleVerified, string? UnitPrice,
    SetContents? SetContents);

internal sealed record LotReadbackRow(string InventoryId, Guid OfferId, Guid BindingId, Guid BindingSweepId,
    DateTime BindingObservedAt, DateTime? ObservedAt, string State, LotReadbackExpected Expected,
    ObservedInventoryLot? Lot, IReadOnlyList<string> Issues);

internal sealed record LotReadbackPage(string Source, InventorySweepSummary? Attempt, DateTime AsOf,
    IReadOnlyList<LotReadbackRow> Rows, string? NextAfter);

internal sealed partial class LotOwnership
{
    internal async Task<LotReadbackPage> Readback(Guid? sweepId, string? after, int limit, CancellationToken token)
    {
        long cursor = 0;
        if (sweepId == Guid.Empty || (after is not null && !OrderRevisions.ParseOrderId(after, out cursor)) || limit is < 1 or > 100)
            throw new Fault(400, "invalid_lot_readback", "Select a sweep and use a valid inventory ID cursor and limit from 1 to 100.");

        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await using (var mode = Query(connection, tx, "SET TRANSACTION READ ONLY"))
            await mode.ExecuteNonQueryAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        await using var stamp = Query(connection, tx, "SELECT transaction_timestamp()");
        var asOf = (DateTime)(await stamp.ExecuteScalarAsync(token))!;
        var attempt = await InventoryObservations.SelectAttempt(connection, tx, sweepId, token);
        var bindings = await Rows(connection, tx, """
            SELECT active.inventory_id::text,b.offer_id,b.id,b.sweep_id,initial_scope.recorded_at,
                initial_lot.quantity,initial_lot.scope,initial_lot.stock_room_id,initial_lot.description,b.set_contents,b.offer_evidence,
                selected.sequence_no < initial_sweep.sequence_no,observed_scope.recorded_at,
                lot.inventory_id::text,lot.scope,lot.item_number,lot.item_type,lot.condition,lot.completeness,
                lot.color_id,lot.quantity,lot.description,lot.stock_room_id,lot.unit_price,terms.observed,terms.backed
            FROM brickvault.current_sim_lot_bindings active
            JOIN brickvault.sim_lot_bindings b ON b.id=active.id
            JOIN brickvault.sim_inventory_sweeps initial_sweep ON initial_sweep.id=b.sweep_id
            JOIN brickvault.sim_inventory_lots initial_lot ON initial_lot.sweep_id=b.sweep_id AND initial_lot.inventory_id=b.inventory_id
            JOIN brickvault.sim_inventory_scopes initial_scope ON initial_scope.sweep_id=b.sweep_id AND initial_scope.scope=initial_lot.scope
            LEFT JOIN brickvault.sim_inventory_sweeps selected ON selected.id=$1
            LEFT JOIN brickvault.sim_inventory_lots lot ON lot.sweep_id=selected.id AND lot.inventory_id=active.inventory_id
            LEFT JOIN brickvault.sim_inventory_scopes observed_scope ON observed_scope.sweep_id=lot.sweep_id AND observed_scope.scope=lot.scope
            LEFT JOIN LATERAL (
                SELECT p.observed,(p.basis->'offer'->>'backedQuantity')::integer AS backed
                FROM brickvault.sim_publication_intents p
                WHERE p.offer_id=b.offer_id AND (p.binding_id=b.id OR p.attempt_id=b.command_id)
                  AND p.observed->>'inventoryId'=active.inventory_id::text
                  AND (p.state='confirmed' OR p.reason='accepted_remote_observation')
                  AND (p.updated_at<=observed_scope.recorded_at OR
                       (p.attempt_id=b.command_id AND selected.id=b.sweep_id))
                ORDER BY p.updated_at DESC,p.id LIMIT 1
            ) terms ON true
            WHERE active.inventory_id>$2 ORDER BY active.inventory_id LIMIT $3
            """, row => new ReadbackEvidence(row.GetString(0), row.GetGuid(1), row.GetGuid(2), row.GetGuid(3), row.GetDateTime(4),
                row.GetInt32(5), row.GetString(6), OptionalText(row, 7), row.GetString(8), SetContents.Read(row, 9),
                ReadEvidence<LotOwnershipOffer>(row, 10).BackedQuantity, Optional<bool>(row, 11) == true,
                Optional<DateTime>(row, 12), row.IsDBNull(13) ? null : ObservedInventoryLot.Read(row, 13),
                row.IsDBNull(24) ? null : ReadEvidence<PublicationListing>(row, 24), Optional<int>(row, 25)),
            token, Nullable(NpgsqlDbType.Uuid, attempt?.Id), cursor, limit + 1);
        string? next = null;
        if (bindings.Count > limit)
        {
            bindings.RemoveAt(limit);
            next = bindings[^1].InventoryId;
        }
        var offers = (await Offers(connection, tx, bindings.Select(binding => binding.OfferId).ToArray(), token))
            .ToDictionary(candidate => candidate.Offer.Id);
        var result = bindings.Select(binding =>
        {
            var current = offers[binding.OfferId];
            return CompareReadback(binding, current.Offer, current.Current && current.Eligible && current.ConfirmedOrigin,
                current.VerifiedBacking, attempt?.Status);
        }).ToArray();
        await tx.CommitAsync(token);
        return new(Source, attempt, asOf, result, next);
    }

    internal sealed record ReadbackEvidence(string InventoryId, Guid OfferId, Guid BindingId, Guid BindingSweepId,
        DateTime BindingObservedAt, int InitialQuantity, string Scope, string? StockRoomId, string Description,
        SetContents? SetContents, int InitialBackedQuantity, bool PredatesEvidence, DateTime? ObservedAt, ObservedInventoryLot? Lot,
        PublicationListing? Authorized = null, int? AuthorizedBacking = null);

    internal static LotReadbackRow CompareReadback(ReadbackEvidence binding, LotOwnershipOffer offer, bool verifiedOffer,
        bool verifiedBacking, string? sweepStatus)
    {
        var issues = new List<string>();
        if (sweepStatus is null) issues.Add("no_sweep");
        else if (sweepStatus != "complete") issues.Add("incomplete_sweep");
        if (binding.PredatesEvidence) issues.Add("sweep_predates_binding_evidence");
        if (sweepStatus is not null && binding.Lot is null) issues.Add("lot_not_observed");

        verifiedOffer &= offer.SetContents == binding.SetContents;
        if (!verifiedOffer) issues.Add("local_offer_unverified");
        // All recorded backing originally belonged to the observed destination. Buyer reservations already remove
        // their shares from current_offer_backing. A partial listing has no verified local quantity target.
        var baseline = binding.Authorized?.Quantity ?? binding.InitialQuantity;
        var backing = binding.AuthorizedBacking ?? binding.InitialBackedQuantity;
        int? quantity = baseline == backing ? offer.BackedQuantity :
            binding.Authorized is not null && offer.BackedQuantity == backing ? baseline : null;
        if (quantity is null) issues.Add("local_quantity_baseline_unverified");
        if (!verifiedBacking) issues.Add("local_backing_unverified");
        if (!verifiedOffer || !verifiedBacking) quantity = null;

        if (!offer.PriceScaleVerified) issues.Add("local_price_unverified");
        if (offer.Currency != "USD") issues.Add("price_currency_unverified");
        // The fixed fictional store quotes USD. No provider currency conversion is inferred.
        var price = binding.Authorized?.Terms.UnitPriceMinor ?? offer.UnitPriceMinor;
        var description = binding.Authorized?.Terms.Description ?? binding.Description;
        var scope = binding.Authorized?.ProviderScope ?? binding.Scope;
        var room = binding.Authorized is null ? binding.StockRoomId : binding.Authorized.Terms.StockRoomId;
        var expectedPrice = offer.PriceScaleVerified && offer.Currency == "USD"
            ? (price / 100m).ToString("0.00", CultureInfo.InvariantCulture) : null;
        var expected = new LotReadbackExpected(binding.InitialQuantity, offer.BackedQuantity, quantity,
            scope, room, description, offer.Currency, price, offer.PriceScaleVerified,
            expectedPrice, offer.SetContents);
        var mismatch = new List<string>();
        if (binding.Lot is { } lot && !binding.PredatesEvidence)
        {
            if (lot.UnitPrice is null) issues.Add("observed_price_unknown");
            if (verifiedOffer && !LotOwnershipRules.SameVariant(lot, offer)) mismatch.Add("catalog_identity_mismatch");
            if (lot.Scope != scope || lot.StockRoomId != room) mismatch.Add("scope_mismatch");
            if (lot.Description != description) mismatch.Add("description_mismatch");
            if (quantity is int units && lot.Quantity != units) mismatch.Add("quantity_mismatch");
            if (expectedPrice is not null && lot.UnitPrice is not null &&
                OrderSnapshot.AmountValue(lot.UnitPrice) != OrderSnapshot.AmountValue(expectedPrice)) mismatch.Add("unit_price_mismatch");
        }

        var state = sweepStatus != "complete" || binding.PredatesEvidence ? "unverified" :
            binding.Lot is null ? "missing" : mismatch.Count > 0 ? "mismatch" : issues.Count > 0 ? "unverified" : "matched";
        issues.AddRange(mismatch);
        return new(binding.InventoryId, binding.OfferId, binding.BindingId, binding.BindingSweepId, binding.BindingObservedAt,
            binding.ObservedAt, state, expected, binding.Lot, issues);
    }
}
