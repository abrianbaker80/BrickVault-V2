using System.Text.Json.Serialization;

namespace BrickVault.Api;

internal sealed record ReleaseCustomerDemandHoldCommand
{
    public required Guid CommandId { get; init; }
    public required string OrderId { get; init; }
    public required int Revision { get; init; }
    public required string InventoryId { get; init; }
    public required string SelectionToken { get; init; }
    public required Guid HoldId { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public BuildProjectLink? ReviewedProject { get; init; }
    public required int Quantity { get; init; }
    public required string Reason { get; init; }
}

internal sealed record DemandProject(Guid Id, int Revision, string OriginalName, int CurrentRevision, string CurrentName);
internal sealed record CustomerDemandHold(Guid Id, string Purpose, int RemainingQuantity, int? MinimumReleaseQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] DemandProject? Project = null);
internal sealed record CustomerDemandPosition(Guid PositionId, Guid PurchaseId, Guid DeliveryId, Guid LocationId, string LocationCode,
    int PhysicalQuantity, int? ObservedQuantity, int OfferBackedQuantity, int BuyerReservedQuantity, int TotalBuyerReservedQuantity,
    Guid? ShortageId, Guid? ObservationId, IReadOnlyList<CustomerDemandHold> ProjectHolds);
internal sealed record DemandProjectReview(int Revision, string Name);
internal sealed record CustomerDemandHoldRelease(Guid CommandId, Guid HoldId, Guid ReleaseId, Guid EventId, int Quantity, int AllocatedQuantity, Guid PositionId,
    DateTime RecordedAt,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] DemandProject? Project = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] DemandProjectReview? ReviewedProject = null);
internal sealed record FinishedDemandPosition(Guid PositionId, Guid LocationId, string BinCode, bool Reserved,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ToteCode,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ParcelLabel);
internal sealed record CustomerDemandLine(string InventoryId, int? SourceLineRevision, int Quantity, string Status, string? Reason, Guid? BindingId, Guid? OfferId,
    int ProtectedQuantity, int BackedQuantity, int ShortfallQuantity, IReadOnlyList<CustomerDemandPosition> Positions, string? SelectionToken,
    CustomerDemandHoldRelease? LastHoldRelease, Guid? EventId, Guid? IntakeEventId,
    [property:System.Text.Json.Serialization.JsonIgnore(Condition=System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)] int? ShippedQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDemandPosition? Finished = null);
internal sealed record CustomerDemandPage(string Source, string OrderId, int Revision, string ProviderStatus,
    IReadOnlyList<CustomerDemandLine> Lines,
    [property:System.Text.Json.Serialization.JsonIgnore(Condition=System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    OpeningProtection? Protection = null);
