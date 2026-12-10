using System.Text.Json.Serialization;

namespace BrickVault.Api;

internal sealed record PricingRuleCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] string Currency,
    [property: JsonRequired] int ExpectedRevision, [property: JsonRequired] string GuideType, [property: JsonRequired] string Statistic,
    [property: JsonRequired] int MultiplierBasisPoints, [property: JsonRequired] int MaxAgeHours, [property: JsonRequired] string Reason);
internal sealed record PricingRule(Guid Id, string Currency, int Revision, string GuideType, string Statistic,
    int MultiplierBasisPoints, int MaxAgeHours, string Rounding, string Reason, DateTime RecordedAt);

internal sealed record PricingControlCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] int ExpectedRevision,
    [property: JsonRequired] int? OverrideMinor, [property: JsonRequired] bool Locked, [property: JsonRequired] string Reason);
internal sealed record PricingControl(Guid Id, Guid BindingId, int Revision, PricingMoney? Override, bool Locked, string Reason,
    DateTime RecordedAt);
internal sealed record PricingMoney(string Currency, int Scale, int Minor);
internal sealed record PricingLotIdentity(Guid BindingId, Guid OfferId, string InventoryId, string ItemType, string ItemNumber,
    string Condition, int ColorId, string? Completeness, SetContents? SetContents, string Currency, int Scale);

internal sealed record PricingRefreshCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] Guid RuleId);
internal sealed record PricingGuideScope(string Source, string ItemType, string ItemNumber, string Condition, int ColorId,
    string GuideType, string Currency, string Coverage);
internal sealed record PricingGuideEvidence(string Minimum, string Maximum, string Average, string QuantityWeighted,
    int SampleCount, int Quantity);
internal sealed record PricingGuideAttempt(Guid Id, Guid BindingId, Guid RuleId, PricingGuideScope Scope, string Status,
    PricingGuideEvidence? Evidence, string? Failure, DateTime AttemptedAt, DateTime? FinishedAt);

internal sealed record PricingObservation(PricingMoney? Price, DateTime ObservedAt, string Source);
internal sealed record PricingConfirmation(PricingMoney Price, Guid IntentId, Guid AttemptId, int Revision, DateTime ConfirmedAt);
internal sealed record PricingRecommendation(PricingMoney Price, string Source, Guid DecisionId, Guid? GuideAttemptId,
    DateTime? ValidUntil, string? InputValue);
internal sealed record PricingLot(PricingLotIdentity Lot, bool Current, PricingMoney? OriginalOffer, PricingControl? Control,
    PricingRule? Rule, PricingGuideAttempt? LastGuideAttempt, PricingGuideAttempt? LastKnownGuide,
    PricingRecommendation? Recommendation, PricingObservation? Observed, PricingConfirmation? Confirmed,
    IReadOnlyList<string> Locations, IReadOnlyList<string> Reasons);

internal sealed record PricingPreviewCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] Guid[] BindingIds);
internal sealed record PricingSendCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] string Token,
    [property: JsonRequired] string Reason);
internal sealed record PricingLine(Guid BindingId, PricingLot Snapshot, string State, string? Reason, Guid? IntentId,
    int? PublicationRevision, Guid? AttemptId, PricingConfirmation? Confirmation);
internal sealed record PricingBatchSummary(Guid Id, DateTime CreatedAt, int SelectedCount, DateTime? SentAt,
    int AuthorizedCount, int ConfirmedCount);
internal sealed record PricingBatch(Guid Id, string Token, DateTime CreatedAt, Guid? SendCommandId, DateTime? SentAt, string? SendReason,
    IReadOnlyList<PricingLine> Lines);
internal sealed record PricingPage(DateTime AsOf, IReadOnlyList<PricingRule> Rules, IReadOnlyList<PricingLot> Lots, Guid? NextAfter,
    IReadOnlyList<PricingBatchSummary> RecentBatches);
internal sealed record PricingHistoryEvent(Guid Id, DateTime RecordedAt, string Kind, PricingControl? Control, PricingGuideAttempt? Guide,
    PricingLine? BatchLine);
internal sealed record PricingLotHistory(DateTime AsOf, PricingLot Lot, IReadOnlyList<PricingHistoryEvent> Events, Guid? NextBefore);
