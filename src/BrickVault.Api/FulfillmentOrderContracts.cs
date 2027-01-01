namespace BrickVault.Api;

internal sealed record FulfillmentAddress(string? Recipient, string? Full, string? CountryCode)
{
    internal bool Usable() => Recipient is { Length: > 0 and <= 256 } && !string.IsNullOrWhiteSpace(Recipient) &&
        !Recipient.Any(char.IsControl) && Full is { Length: > 0 and <= 2048 } && !string.IsNullOrWhiteSpace(Full) &&
        !Full.Any(c => char.IsControl(c) && c is not ('\r' or '\n' or '\t')) &&
        CountryCode is { Length: 2 } && CountryCode.All(c => c is >= 'A' and <= 'Z');
}

internal sealed record FulfillmentTerms(string? ShippingMethod, FulfillmentAddress Address, string? PaymentMethod,
    string? PaymentStatus, string? PaymentCurrency, string? PaidAt);
internal sealed record FulfillmentDestination(int Revision, string ShippingMethod, FulfillmentAddress Address, Guid? ReviewId);
internal sealed record FulfillmentAddressCommand(Guid CommandId, string OrderId, int Revision, Guid? ExpectedReviewId,
    string Action, FulfillmentAddress? Address, string Reason);
internal sealed record FulfillmentAddressReview(Guid CommandId, int Revision, string Action, FulfillmentAddress Address,
    string Reason, DateTime RecordedAt);
internal sealed record FulfillmentOrderRow(string OrderId, int? Revision, string? ProviderStatus, string AddressState,
    bool Pickup, bool Review, long Shortage, string NextAction, string? ShippingMethod, string? PaymentStatus);
internal sealed record FulfillmentQueueCounts(int All, int Ready, int Review, int Shortage, int Pickup, int Closed);
internal sealed record FulfillmentQueue(string Filter, FulfillmentQueueCounts Counts, IReadOnlyList<FulfillmentOrderRow> Orders,
    string? NextBefore);
internal sealed record FulfillmentOrderEvent(Guid Id, string Kind, int? Revision, string? Outcome, DateTime RecordedAt,
    FulfillmentAddress? Address, string? Reason);
internal sealed record FulfillmentSourcePosition(Guid PositionId, Guid PurchaseId, Guid DeliveryId, Guid LocationId,
    string LocationCode, int Quantity);
internal sealed record FulfillmentOrderLine(string InventoryId, string? ItemNumber, string? ItemType, int? ColorId, string? Condition, string? Completeness,
    string? Description, string? UnitPrice, string? CurrencyCode, int Quantity, int Reserved, int Shortfall, string? Reason,
    IReadOnlyList<FulfillmentSourcePosition> Sources,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    FinishedFulfillmentSource? Finished = null);
internal sealed record OpeningReservation(string InventoryId, int Reserved, int InBin, int InTote, int Packed, int Shipped);
internal sealed record OpeningDemandOrder(string OrderId, int? Revision, int? RequestedQuantity, long ProtectedQuantity,
    long? IncrementalQuantity, IReadOnlyList<string> Blockers);
internal sealed record OpeningDemandPosition(Guid PositionId, Guid LocationId, string BinCode, int BinQuantity,
    long ProtectedQuantity, int BuildQuantity, int UnclaimedQuantity, IReadOnlyList<string> Blockers);
internal sealed record OpeningDemandReview(string InventoryId, IReadOnlyList<OpeningDemandOrder> Orders,
    IReadOnlyList<OpeningDemandPosition> Positions, long? IncrementalQuantity, long? EligibleUnclaimedQuantity,
    long? Shortfall, IReadOnlyList<string> Blockers);
internal sealed record FulfillmentOrderDetail(FulfillmentOrderRow Order, FulfillmentTerms? Terms, FulfillmentAddress? OriginalAddress,
    FulfillmentAddress? EffectiveAddress, FulfillmentAddressReview? AddressReview, OrderCost? Cost,
    IReadOnlyList<FulfillmentOrderLine> Lines, IReadOnlyList<OpeningReservation> OpeningReservations,
    IReadOnlyList<FulfillmentOrderEvent> Timeline, string? NextEventBefore, IReadOnlyList<OpeningDemandReview> OpeningDemandReviews,
    IReadOnlyList<OpeningReservationChoice> ReservationChoices, OpeningProtection? Protection);
