using System.Text.Json.Serialization;
using Npgsql;

namespace BrickVault.Api;

internal sealed record OpeningRegisterPage(long MatchingPositions, long MatchingUnits,
    IReadOnlyList<FinancialOpeningPosition> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] long MatchingProjectPositions = 0)
{
    private static readonly IComparer<FinancialOpeningPosition> ByPosition =
        Comparer<FinancialOpeningPosition>.Create((x,y) => x.PositionId.CompareTo(y.PositionId));

    private const long MaxExactCount = 9_007_199_254_740_991;

    internal static async Task<OpeningRegisterPage?> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        string term, Guid? locationId, Guid? positionId, Guid? after, int limit, CancellationToken ct)
    {
        // Keep only one page and a lookahead, but reconcile the entire requested
        // location/position scope, even if the search matches none of its rows.
        var admitted = false;
        long positions = 0, units = 0, projects = 0;
        List<FinancialOpeningPosition> rows = [];
        await foreach (var entry in OpeningValuation.Read(connection, tx, ct, locationId, positionId, term, storage: true))
        {
            admitted = true;
            if (!entry.MatchesSearch) continue;
            var p = entry.Position;
            positions++;
            if (p.ProjectId.HasValue) projects++;
            units += p.BinQuantity;
            if (units > MaxExactCount || positions > MaxExactCount) throw OpeningValuation.Incomplete();
            // Project rows arrive with their source, not in hold ID order.
            if (after.HasValue && p.PositionId.CompareTo(after.Value) <= 0) continue;
            if (rows.Count > limit && p.PositionId.CompareTo(rows[^1].PositionId) > 0) continue;
            var at = rows.BinarySearch(p, ByPosition);
            if (at >= 0) throw OpeningValuation.Incomplete();
            rows.Insert(~at, p);
            if (rows.Count > limit + 1) rows.RemoveAt(limit + 1);
        }
        return admitted ? new(positions, units, rows, projects) : null;
    }

    internal static StockRegisterPage Merge(DateTime asOf, long receiptPositions, long receiptUnits,
        List<StockRegisterRow> receipts, int limit, OpeningRegisterPage? opening, FinishedRegisterPage? finished)
    {
        var built = finished?.MatchingPositions ?? 0;
        var extraPositions = (opening?.MatchingPositions ?? 0) + built;
        var extraUnits = (opening?.MatchingUnits ?? 0) + built - (finished?.MatchingLost ?? 0);
        if (receiptPositions < 0 || receiptUnits < 0 || receiptPositions > MaxExactCount - extraPositions ||
            receiptUnits > MaxExactCount - extraUnits) throw OpeningValuation.Incomplete();

        // Merge the ordered source pages with a single cursor across all origins.
        var keys = receipts.Select(r => r.Layer.PlacementId)
            .Concat((opening?.Rows ?? []).Select(p => p.PositionId))
            .Concat((finished?.Rows ?? []).Select(p => p.PositionId)).Order().Take(limit + 1).ToArray();
        if (keys.Distinct().Count() != keys.Length) throw OpeningValuation.Incomplete();
        Guid? next = null;
        if (keys.Length > limit)
        {
            var last = keys[limit - 1];
            next = last;
            receipts.RemoveAll(r => r.Layer.PlacementId.CompareTo(last) > 0);
            if (opening is not null) opening = opening with { Rows = opening.Rows.TakeWhile(p => p.PositionId.CompareTo(last) <= 0).ToList() };
            if (finished is not null) finished = finished with { Rows = finished.Rows.TakeWhile(p => p.PositionId.CompareTo(last) <= 0).ToList() };
        }
        return new("inventory-positions", asOf, true, receiptPositions + extraPositions,
            receiptUnits + extraUnits, next, receipts, opening, finished);
    }
}
