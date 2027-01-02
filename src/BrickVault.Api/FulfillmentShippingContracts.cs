namespace BrickVault.Api;

internal sealed record FulfillmentRefundCommand(Guid CommandId, string OrderId, int ExpectedRevision, int ExpectedSequence,
    string Status, string Evidence, string? ExternalReference, decimal? Amount, string? Currency);
internal sealed record FulfillmentRefundReview(int Sequence, string Status, string Evidence, string? ExternalReference, decimal? Amount,
    string? Currency, DateTime RecordedAt);
internal sealed record FulfillmentRefundPage(IReadOnlyList<FulfillmentRefundReview> Reviews);
internal sealed record FulfillmentClosureCommand(Guid CommandId, string OrderId, string OriginalKind, string ClientDigest, string Reason);
internal sealed record ShippingDocumentCommand(Guid CommandId, string OrderId, int ExpectedRevision, string Kind,
    string Format, Guid? ParcelId, int? ExpectedPackVersion, Guid? ExpectedAddressReviewId, string? ExpectedPickBasis);
internal sealed record FinishedPostagePack(Guid PackId, Guid PositionId, Guid EventId, Guid BindingId);
internal sealed record ParcelPostageCommand(Guid CommandId, string OrderId, int ExpectedRevision, Guid ParcelId,
    int ExpectedPackVersion, Guid? ExpectedAddressReviewId, bool DestinationConfirmed, Guid? ExistingPostageId,
    string? Carrier, string? Service, string? PurchaseReference, decimal? ActualCost, string? Currency,
    string? TrackingNumber, byte[]? LabelPdf)
{
    // Omit for older commands so their persisted request digests still match.
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<FinishedPostagePack>? FinishedPacks { get; init; }
}
internal sealed record ShippingDocumentRow(Guid Id, string Kind, string Format, Guid? ParcelId, int OrderRevision,
    int? PackVersion, DateTime IssuedAt, string Digest, Guid? PostageId, string? Carrier, string? Service,
    string? PurchaseReference, decimal? ActualCost, string? Currency, string? TrackingNumber, bool LabelAvailable, Guid? AddressReviewId)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<FinishedPostagePack>? FinishedPacks { get; init; }
}
internal sealed record ShippingLine(string LotId, string Bin, string Item, string Name, int? Color, string Condition, int Quantity,
    Guid PositionId, string VariantDetails);
internal sealed record FulfillmentShippingPage(string OrderId, int Revision, string AddressState, Guid? AddressReviewId,
    bool ShippingEligible, bool OpeningStock, bool MissingOpeningClaim, int OpeningVersion, IReadOnlyList<OpeningParcel> OpeningParcels,
    FulfillmentAddress? Destination, string PickBasis, IReadOnlyList<ShippingLine> PickLines, IReadOnlyList<FulfillmentParcel> Parcels,
    IReadOnlyList<ShippingDocumentRow> Documents, Guid? NextBefore)
{
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingDefault)]
    public bool ProtectedOpening { get; init; }
    [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
    public IReadOnlyList<FinishedFulfillmentSource>? Finished { get; init; }
}
internal sealed record ShippingFile(byte[] Bytes, string Type, string? DownloadName);
