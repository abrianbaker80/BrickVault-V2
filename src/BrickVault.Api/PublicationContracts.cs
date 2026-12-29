namespace BrickVault.Api;

internal sealed record PublicationTier(int MinimumQuantity, int UnitPriceMinor);

internal sealed record PublicationTerms(string? Description, string? PrivateRemarks, int? UnitPriceMinor,
    int? Bulk, bool? Retain, string? StockRoomId, IReadOnlyList<PublicationTier>? Tiers);

internal sealed record PublicationListing(string? InventoryId, string ItemNumber, string ItemType, string Condition,
    string? Completeness, int ColorId, SetContents? SetContents, int Quantity, PublicationTerms Terms, string ProviderScope);

internal sealed record PublicationOffer(Guid Id, string ItemNumber, string ItemType, string Condition,
    string? Completeness, int ColorId, SetContents? SetContents, int BackedQuantity, string Currency,
    int UnitPriceMinor, bool Eligible, string EvidenceToken,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)] string? BuyerDescription = null);

internal sealed record PublicationPreview(Guid OfferId, string Token, PublicationOffer Offer, Guid? BindingId,
    PublicationListing? Observed, PublicationListing? Desired, IReadOnlyList<Guid> OpenEffectIds, IReadOnlyList<string> Reasons,
    IReadOnlyList<string> Operations);

internal sealed record PublicationIntentCommand
{
    public required Guid CommandId { get; init; }
    public required Guid OfferId { get; init; }
    public required string Token { get; init; }
    public required string Operation { get; init; }
    public int? QuantityDelta { get; init; }
    public int? TargetQuantity { get; init; }
    public PublicationTerms? Terms { get; init; }
    public required string Reason { get; init; }
}

internal sealed record PublicationResolutionCommand
{
    public required Guid CommandId { get; init; }
    public required string ReviewToken { get; init; }
    public required string Resolution { get; init; }
    public required string Reason { get; init; }
}

internal sealed record PublicationOutcome(string Code, int? HttpStatus, int? MetaCode, bool Sent, string? ReturnedInventoryId);

internal sealed record PublicationEvent(int Revision, string State, string Reason, DateTime RecordedAt, Guid? CommandId,
    Guid? AttemptId, PublicationOutcome? Outcome, string? OperatorReason);

internal sealed record PublicationRow(Guid Id, Guid OfferId, string Operation, string State, string Reason, string ReviewToken,
    PublicationListing? Before, PublicationListing? Desired, PublicationListing? Observed, Guid? AttemptId,
    PublicationOutcome? Outcome, IReadOnlyList<string> AffectedInventoryIds, DateTime CreatedAt, DateTime UpdatedAt,
    bool Fenced, IReadOnlyList<PublicationEvent> Events, string IntentReason, IReadOnlyList<string> Resolutions);

internal sealed record PublicationJournalFence(Guid Id, Guid OfferId, string State);

internal sealed record PublicationPage(string Source, IReadOnlyList<PublicationRow> Rows,
    PublicationJournalFence? ActiveFence, Guid? NextBefore, IReadOnlyList<PublicationListing> RemoteOnly, DateTime? ObservedAt);

internal sealed record PublicationWork(Guid? IntentId, string Status, int RetryAfterSeconds);
