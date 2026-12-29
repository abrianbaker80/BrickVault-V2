using Npgsql;

namespace BrickVault.Api;

internal sealed record OpeningRegisterPage(long MatchingPositions, long MatchingUnits,
    IReadOnlyList<FinancialOpeningPosition> Rows)
{
    private const long MaxExactCount = 9_007_199_254_740_991;

    internal static async Task<OpeningRegisterPage?> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        string term, Guid? locationId, Guid? positionId, Guid? after, int limit, CancellationToken ct)
    {
        // Keep only one page and a lookahead, but reconcile the entire requested
        // location/position scope, even if the search matches none of its rows.
        var admitted = false;
        long positions = 0, units = 0;
        List<FinancialOpeningPosition> rows = [];
        await foreach (var entry in OpeningValuation.Read(connection, tx, ct, locationId, positionId, term))
        {
            admitted = true;
            if (!entry.MatchesSearch) continue;
            var p = entry.Position;
            positions++;
            units += p.BinQuantity;
            if (units > MaxExactCount || positions > MaxExactCount) throw OpeningValuation.Incomplete();
            if (rows.Count <= limit && (!after.HasValue || p.PositionId.CompareTo(after.Value) > 0))
                rows.Add(p);
        }
        return admitted ? new(positions, units, rows) : null;
    }

    internal StockRegisterPage Merge(DateTime asOf, long receiptPositions, long receiptUnits,
        List<StockRegisterRow> receipts, int limit)
    {
        if (receiptPositions < 0 || receiptUnits < 0 || receiptPositions > MaxExactCount - MatchingPositions ||
            receiptUnits > MaxExactCount - MatchingUnits) throw OpeningValuation.Incomplete();

        // Guid.CompareTo orders unsigned fields in canonical UUID order, as
        // PostgreSQL does. Each source supplied up to limit + 1 ordered keys.
        // A shared key across origins was rejected during reconciliation.
        var keys = receipts.Select(r => r.Layer.PlacementId).Concat(Rows.Select(p => p.PositionId))
            .Order().Take(limit + 1).ToArray();
        Guid? next = null;
        var opening = this;
        if (keys.Length > limit)
        {
            var last = keys[limit - 1];
            next = last;
            receipts.RemoveAll(r => r.Layer.PlacementId.CompareTo(last) > 0);
            opening = this with { Rows = Rows.TakeWhile(p => p.PositionId.CompareTo(last) <= 0).ToList() };
        }
        return new("inventory-positions", asOf, true, receiptPositions + MatchingPositions,
            receiptUnits + MatchingUnits, next, receipts, opening);
    }
}
