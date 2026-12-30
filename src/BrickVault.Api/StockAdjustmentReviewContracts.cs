using System.Text.Json.Serialization;

namespace BrickVault.Api;

internal sealed record AdjustmentReceiptEvidence(Guid DeliveryId, string DeliveryReference, int DeliveryQuantity,
    decimal? ItemCostMinor, string Currency, Guid OriginPlacementId, Guid CatalogId, int CatalogRevision);

internal sealed record AdjustmentOfferBacking(Guid Id, int BackedQuantity, int UnitPriceMinor, string Currency,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] bool? DraftReductionEligible = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] bool? PriceScaleVerified = null);

internal sealed record AdjustmentProjectCustody(Guid HoldId, Guid ProjectId, int ProjectRevision, string ProjectName, int RemainingQuantity);

internal sealed record StockAdjustmentReview(string Scope, DateTime AsOf, bool Complete, LocationRow Location,
    Guid PositionId, Guid CaseId, Guid PurchaseId, int PurchaseRevision, AdjustmentReceiptEvidence Receipt,
    StockCountObservation LatestObservation, int LedgerQuantity, int CandidateLossQuantity, int PostLossLedgerQuantity,
    int ProtectedProjectQuantity, int ProtectedProjectShortfall, int OfferBackedQuantity, int OfferCount,
    int? OfferCapacityAfterLoss, int? MinimumOfferBackingReduction, IReadOnlyList<AdjustmentOfferBacking> Offers,
    string? NextAfter,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? QuarantinedQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] bool? QuarantineBlocksLoss = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] int? BuyerReservedQuantity = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] AdjustmentProjectCustody? ProjectCustody = null) : IBuyerStockProjection;
