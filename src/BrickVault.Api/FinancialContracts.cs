using System.Text.Json.Serialization;

namespace BrickVault.Api;

internal sealed record FinancialFact(
    string Kind, string Basis, DateTime OccurredAt, string DateBasis, string? Currency, decimal? Amount,
    Guid EvidenceId, string Evidence, string? ExternalReference = null, string? OrderId = null,
    int? OrderRevision = null, Guid? PurchaseId = null, Guid? DeliveryId = null, Guid? PositionId = null,
    Guid? ParcelId = null, string? InventoryId = null, Guid? OfferId = null, int? Quantity = null, string? Slots = null,
    decimal? RecordedMinor = null, string? AmountPrecision = null)
{
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public Guid? FinishedPackId { get; init; }
    internal DateTime? KnownAt { get; init; }
    internal DateTime? AllocateBefore { get; init; }
    internal DateTime? MerchandiseThrough { get; init; }
}

internal sealed record FinancialOrderTotal(
    string OrderId, string? Currency, decimal? KnownMerchandise, decimal? KnownSellerRevenue, decimal? KnownDiscount,
    decimal? KnownFees, decimal? KnownPostage, decimal? KnownRefund, decimal? KnownCostOfGoods, decimal? KnownPassThrough,
    decimal? KnownContribution, int ShippedQuantity, int ReturnedQuantity, int KnownBasisQuantity, IReadOnlyList<string> Missing);

internal sealed record FinancialLayerTotal(
    Guid PurchaseId, Guid? DeliveryId, string Currency, decimal? KnownMerchandise, decimal? KnownDiscount,
    decimal? KnownFees, decimal? KnownCostOfGoods, decimal? KnownContribution, int ShippedQuantity,
    int ReturnedQuantity, int KnownBasisQuantity, IReadOnlyList<string> Missing);

internal sealed record FinancialCurrencyTotal(
    string? Currency, decimal? KnownMerchandise, decimal? KnownSellerRevenue, decimal? KnownDiscount, decimal? KnownFees,
    decimal? KnownPostage, decimal? KnownRefund, decimal? KnownCostOfGoods, decimal? KnownPassThrough,
    decimal? KnownContribution, int IncompleteOrderCount);

internal sealed record FinancialInventoryPosition(
    Guid PurchaseId, Guid DeliveryId, string Reference, string Currency, int OriginalQuantity, int OpenQuantity,
    decimal? OriginalItemCost, decimal? RemainingItemCost, decimal? RemainingLandedAdjustment, decimal? KnownLostAdjustment,
    decimal? UnallocatedTransformAdjustment, bool LandedCoverageComplete, Guid? SourceDeliveryId, decimal? RecordedItemCostMinor,
    string ItemCostPrecision, Guid BasisRootDeliveryId, int KnownBasisQuantity);

internal sealed record OpeningProjectBin(Guid HoldId, Guid ProjectId, Guid LocationId, string BinCode, int Quantity);

internal sealed record FinancialOpeningPosition(
    Guid RunId, Guid PositionId, Guid LocationId, string BinCode, string InventoryId, string ItemNumber,
    int ColorId, string Condition, string Currency, int OriginalQuantity, int OpenQuantity, int ShippedQuantity,
    int BuildQuantity, int CustomerQuantity, int UnclaimedQuantity,
    [property: JsonNumberHandling(JsonNumberHandling.WriteAsString)] decimal UnitCost,
    [property: JsonNumberHandling(JsonNumberHandling.WriteAsString)] decimal OriginalItemCost,
    [property: JsonNumberHandling(JsonNumberHandling.WriteAsString)] decimal RemainingItemCost,
    [property: JsonNumberHandling(JsonNumberHandling.WriteAsString)] decimal ShippedItemCost, int BinQuantity,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] bool CountShortageOpen = false,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<OpeningProjectBin>? ProjectBins = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? ProjectId = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] Guid? SourcePositionId = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] int ConsumedQuantity = 0,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)]
    [property: JsonNumberHandling(JsonNumberHandling.WriteAsString)] decimal ConsumedItemCost = 0)
{
    internal bool IncludesFinishedMaterials { get; init; }
    internal int CheckedOut => ProjectBins?.Sum(b => b.Quantity) ?? 0;
    internal long ReservedInBin => (long)BinQuantity - BuildQuantity + CheckedOut - UnclaimedQuantity;
}

internal sealed record FinancialEstimate(string Currency, decimal? AskingValue, int Quantity, int UnverifiedQuantity);
internal sealed record FinancialOrderContext(string OrderId, int Revision, bool HandedOff);
internal sealed record FinancialAllocationReceipt(Guid DeliveryId, string Reference, int Quantity);
internal sealed record FinancialInvoiceCandidate(
    Guid Id, Guid PurchaseId, int PurchaseRevision, string Kind, string Currency, int ResidualMinor,
    string Source, IReadOnlyList<FinancialAllocationReceipt> Receipts);

internal sealed record FinancialReport(
    DateOnly From, DateOnly Through, DateTime AsOf, IReadOnlyList<FinancialFact> Facts,
    IReadOnlyList<FinancialOrderTotal> OrderTotals, IReadOnlyList<FinancialLayerTotal> PurchaseTotals,
    IReadOnlyList<FinancialLayerTotal> BatchTotals, IReadOnlyList<FinancialCurrencyTotal> Totals,
    IReadOnlyList<FinancialInventoryPosition> Inventory, IReadOnlyList<FinancialOpeningPosition> OpeningInventory,
    IReadOnlyList<FinancialEstimate> Estimates,
    IReadOnlyList<FinancialOrderContext> Orders, IReadOnlyList<FinancialInvoiceCandidate> InvoiceCandidates,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<FinishedValue>? FinishedInventory = null,
    [property: JsonIgnore] bool HasFinishedDispositions = false);

internal sealed record FinancialSettlementCommand(Guid CommandId, string OrderId, int ExpectedRevision, string Kind,
    string Currency, [property:System.Text.Json.Serialization.JsonRequired] decimal Amount,
    DateOnly EffectiveDate, string ExternalReference, string Evidence);

internal sealed record FinancialInvoiceCommand(Guid CommandId, Guid ComponentId, Guid DeliveryId, int ExpectedPurchaseRevision,
    int AmountMinor, string Evidence);

internal sealed record FinancialInvoiceClosureCommand(Guid CommandId, string ClientDigest, string InspectionEvidence);
