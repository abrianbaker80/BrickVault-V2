namespace BrickVault.Api;

internal sealed record FulfillmentCommand
{
    public required Guid CommandId { get; init; }
    public required int ExpectedOrderRevision { get; init; }
    public required int ExpectedVersion { get; init; }
    public required string Action { get; init; }
    public string? InventoryId { get; init; }
    public Guid? PositionId { get; init; }
    public Guid? DestinationLocationId { get; init; }
    public Guid? PickId { get; init; }
    public string? ToteCode { get; init; }
    public Guid? ParcelId { get; init; }
    public string? ParcelLabel { get; init; }
    public int? Quantity { get; init; }
    public string? BinCode { get; init; }
    public string? ItemNumber { get; init; }
    public int? ColorId { get; init; }
    public string? Condition { get; init; }
    public string? Reason { get; init; }
    public string? Evidence { get; init; }
    public string? SourceState { get; init; }
    public string? Inspection { get; init; }
    // Omission preserves the canonical hash and identified-layer workflow for earlier commands.
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public string? BasisMode { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public Guid? FinishedEventId { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public Guid? FinishedBindingId { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public Guid? FinishedPackId { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public SetContents? FinishedSetContents { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public Guid? PostageDocumentId { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public int? ExpectedPackVersion { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public string? TrackingNumber { get; init; }
}

internal sealed record FulfillmentPickSource(string InventoryId,Guid PositionId,Guid LocationId,string BinCode,
    string ItemNumber,int ColorId,string Condition,int Quantity,Guid DeliveryId,Guid PurchaseId,Guid CatalogId,
    int CatalogRevision,string ItemName,int ShortQuantity,string VariantDetails);
internal sealed record FulfillmentBalance(Guid PickId,string InventoryId,Guid PositionId,Guid DeliveryId,Guid PurchaseId,
    string BinCode,string ItemNumber,int ColorId,string Condition,string ItemName,string ToteCode,Guid? ParcelId,string? ParcelLabel,
    string State,int Quantity,string VariantDetails);
internal sealed record HandoffLabel(Guid DocumentId, string Carrier, string Service, string TrackingNumber, string PurchaseReference);
internal sealed record ShippedBuild(Guid HandoffId, Guid PackId, Guid PositionId, string InventoryId,
    string ItemNumber, string ItemName, string Condition, string VariantDetails, string TrackingNumber,
    int OrderRevision, DateTime HandedAt)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public SetContents? SetContents { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public int? ColorId { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public FinishedShipmentReceipt? Returned { get; init; }
}
internal sealed record FinishedShipmentReceipt(Guid Id, Guid LocationId, string BinCode, string Condition,
    DateTime ReceivedAt, string Reason, string Evidence, bool ReviewRequired, string RestockReview,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    SetContents? ObservedContents);
internal sealed record FulfillmentParcel(Guid Id,string Label,string ToteCode,int PackVersion,int PackedQuantity,Guid? HandoffEventId)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<HandoffLabel>? HandoffLabels { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<ShippedBuild>? ShippedBuilds { get; init; }
}
internal sealed record FulfillmentHistory(Guid Id,Guid? CommandId,int Version,int OrderRevision,string Action,string? InventoryId,
    Guid? PositionId,Guid? ParcelId,string? ToteCode,string? Reason,string? Evidence,DateTime RecordedAt,string? ObservedCondition,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    string? BinCode = null,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    Guid? DestinationLocationId = null,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    Guid? FinishedReviewId = null,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    SetContents? FinishedObservedContents = null);
internal sealed record FulfillmentCost(Guid EventId,Guid PickId,Guid PositionId,Guid DeliveryId,Guid PurchaseId,Guid ParcelId,
    string Action,string Currency,int Quantity,decimal? ItemCostMinor);
internal sealed record FulfillmentAmendment(string InventoryId,int ExcessQuantity);
internal sealed record FulfillmentRestockReview(string InventoryId,int OrderRevision,string Cause,Guid RequestId,Guid ObservationId,
    string State,DateTime? ObservedAt,string? RemoteScope,int? ObservedQuantity,int BackedQuantity);
internal sealed record FulfillmentCustodyPage(string OrderId,int OrderRevision,int Version,string ProviderStatus,bool Current,bool MissingOpeningClaim,
    IReadOnlyList<FulfillmentPickSource> Sources,IReadOnlyList<FulfillmentBalance> Balances,
    IReadOnlyList<FulfillmentParcel> Parcels,IReadOnlyList<FulfillmentHistory> Events,IReadOnlyList<FulfillmentCost> Costs,IReadOnlyList<FulfillmentRestockReview> RestockReviews,
    IReadOnlyList<FulfillmentAmendment> Amendments,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    OpeningPickPage? Opening = null)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingDefault)]
    public bool ProtectedOpening { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingDefault)]
    public bool FinishedReturnBins { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingDefault)]
    public bool FinishedReturnReview { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public bool? FinishedHandoff { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public bool? FinishedReturns { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<FinishedFulfillmentSource>? Finished { get; init; }
}
