namespace BrickVault.Api;

internal sealed record BindSimLotCommand
{
    public required Guid CommandId { get; init; }
    public required Guid SweepId { get; init; }
    public required string InventoryId { get; init; }
    public required Guid OfferId { get; init; }
    public required string SelectionToken { get; init; }
    public SetContents? SetContents { get; init; }
    public required string Reason { get; init; }
}

internal sealed record RetireSimLotCommand
{
    public required Guid CommandId { get; init; }
    public required Guid BindingId { get; init; }
    public required string Reason { get; init; }
}

internal sealed record ResolveSimOrderLotCommand
{
    public required Guid CommandId { get; init; }
    public required string OrderId { get; init; }
    public required int Revision { get; init; }
    public required string InventoryId { get; init; }
    public required string SelectionToken { get; init; }
}

internal sealed record LotOwnershipBacking(Guid PurchaseId, Guid DeliveryId, Guid PositionId, Guid LocationId,
    string LocationCode, int Quantity);
internal sealed record LotOwnershipOffer(Guid Id, Guid OriginPurchaseId, Guid CatalogId, int CatalogRevision,
    string ItemNumber, string ItemType, string Condition, string ColorState, int? ColorId, string Completeness, string? Variant,
    string Currency, int UnitPriceMinor, bool PriceScaleVerified, SetContents? SetContents, int BackedQuantity,
    IReadOnlyList<LotOwnershipBacking> Backing,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)] string? BuyerDescription = null);
internal sealed record LotOwnershipBinding(Guid Id, Guid CommandId, Guid OfferId, string InventoryId, Guid SweepId,
    DateTime ObservedAt, DateTime EffectiveAt, DateTime? RetiredAt, Guid? RetirementCommandId, string? RetirementReason,
    string Reason, SetContents? SetContents, ObservedInventoryLot Lot, LotOwnershipOffer Offer);
internal sealed record LotOwnershipPage(string Source, string InventoryId, Guid? SweepId, DateTime? ObservedAt,
    ObservedInventoryLot? Lot, LotOwnershipOffer? Offer, string? SelectionToken, IReadOnlyList<string> Reasons,
    IReadOnlyList<LotOwnershipBinding> Bindings);

internal sealed record OrderLotResolution(Guid Id, Guid CommandId, DateTime RecordedAt, string State, string? Reason,
    Guid? BindingId, IReadOnlyList<LotOwnershipBacking> Backing);
internal sealed record OrderLotOwnershipLine(string InventoryId, int Quantity, string State, string? Reason, string? SelectionToken,
    LotOwnershipBinding? Binding, IReadOnlyList<LotOwnershipBacking> Backing, OrderLotResolution? Resolution);
internal sealed record OrderLotOwnershipPage(string Source, string OrderId, int Revision, IReadOnlyList<OrderLotOwnershipLine> Lines);
