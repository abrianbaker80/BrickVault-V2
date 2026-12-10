namespace BrickVault.Api;

internal sealed record OrderCost(string? CurrencyCode, string? Subtotal, string? GrandTotal, string? Shipping,
    string? Insurance, string? Etc1, string? Etc2, string? Credit, string? Coupon);
internal sealed record OrderRevisionLine(string InventoryId, string ItemNumber, string ItemType, int ColorId, int Quantity,
    string Condition, string? Completeness, string? Description, string? UnitPrice, string? CurrencyCode, int Batch, int Line);
internal sealed record OrderRevisionEvidence(string? DateOrdered, OrderCost Cost, IReadOnlyList<OrderRevisionLine> Lines);
internal sealed record OrderHeader(string Status, int TotalCount, int UniqueCount, string? DateOrdered, OrderCost Cost,
    FulfillmentTerms? Terms = null);
internal sealed record OrderSnapshot(int SimulatorRevision, int BatchCount, OrderHeader Header, IReadOnlyList<OrderRevisionLine> Lines)
{
    internal bool Matches(OrderRevision revision) => Header.Status == revision.Status && Header.TotalCount == revision.TotalCount &&
        Header.UniqueCount == revision.UniqueCount && Header.DateOrdered == revision.DateOrdered && BatchCount == revision.BatchCount &&
        NormalizeCost(Header.Cost) == NormalizeCost(revision.Cost) && Lines.Select(Lot).SequenceEqual(revision.Lines.Select(Lot)) &&
        Batches(Lines).SequenceEqual(Batches(revision.Lines));

    private static OrderRevisionLine Lot(OrderRevisionLine line) => line with { Batch = 0, Line = 0, UnitPrice = AmountValue(line.UnitPrice) };

    // Lines are stored in numeric lot-ID order. Preserve batch membership across position changes.
    private static IEnumerable<string> Batches(IReadOnlyList<OrderRevisionLine> lines) => lines.GroupBy(line => line.Batch)
        .Select(batch => string.Join(',', batch.Select(line => line.InventoryId))).Order(StringComparer.Ordinal);

    private static OrderCost NormalizeCost(OrderCost cost) => new(cost.CurrencyCode, AmountValue(cost.Subtotal), AmountValue(cost.GrandTotal),
        AmountValue(cost.Shipping), AmountValue(cost.Insurance), AmountValue(cost.Etc1), AmountValue(cost.Etc2), AmountValue(cost.Credit),
        AmountValue(cost.Coupon));

    internal static string? AmountValue(string? amount)
    {
        var value = amount?.Contains('.') == true ? amount.TrimEnd('0').TrimEnd('.') : amount;
        return value == "-0" ? "0" : value;
    }
}
internal sealed record OrderStoreRead(Guid StoreId,string Token);
internal sealed record ShipmentRead(OrderStoreRead Store,string Tracking);
internal sealed record OrderReadResult(OrderSnapshot? Snapshot, string? Stage, string? Reason,
    int? HeaderSimulatorRevision = null, int? ItemsSimulatorRevision = null, ShipmentRead? Shipment = null)
{
    internal int? SimulatorRevision => HeaderSimulatorRevision is int header && ItemsSimulatorRevision is int items
        ? Math.Max(header, items) : HeaderSimulatorRevision ?? ItemsSimulatorRevision;
}
internal sealed record OrderReadAttempt(Guid Id, string OrderId, DateTime StartedAt, DateTime? FinishedAt, string Status,
    string? Reason, string? Stage, int? SimulatorRevision, int? Revision, int? HeaderSimulatorRevision, int? ItemsSimulatorRevision);
internal record OrderRevisionSummary(int Revision, int SimulatorRevision, DateTime ObservedAt, Guid RequestId,
    string Status, int TotalCount, int UniqueCount, int BatchCount);
internal sealed record OrderRevision(int Revision, int SimulatorRevision, DateTime ObservedAt, Guid RequestId,
    string Status, int TotalCount, int UniqueCount, int BatchCount, string? DateOrdered, OrderCost Cost,
    IReadOnlyList<OrderRevisionLine> Lines)
    : OrderRevisionSummary(Revision, SimulatorRevision, ObservedAt, RequestId, Status, TotalCount, UniqueCount, BatchCount);
internal sealed record OrderRevisionPage(string Source, string OrderId, OrderReadAttempt? LatestAttempt, OrderReadAttempt? OpenReview,
    IReadOnlyList<OrderReadAttempt> Attempts, IReadOnlyList<OrderRevisionSummary> Revisions, OrderRevision? Selected, OrderRevision? Previous);
