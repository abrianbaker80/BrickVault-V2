using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record AddPartDraftPrice([property: JsonRequired] int UnitPriceMinor, [property: JsonRequired] string Currency);
internal sealed record AddPartBinLock([property: JsonRequired] int ExpectedVersion);

internal sealed record AddPartCommand : PurchaseChange
{
    [JsonIgnore]
    public override string Kind => "add-part";
    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    public required Guid LocationId { get; init; }
    public required string ConfirmedLocationCode { get; init; }
    public required int Quantity { get; init; }
    [JsonConverter(typeof(ItemCostJson))]
    public required decimal? ItemCostMinor { get; init; }
    public string? Reference { get; init; }
    public int? AmountScaleVersion { get; init; }
    public SetContents? SetContents { get; init; }
    public IntakeDeliveryConfirmation? IntakeConfirmation { get; init; }
    public IntakeLabelIntent? IntakeLabel { get; init; }
    public AddPartDraftPrice? DraftPrice { get; init; }
    [System.Diagnostics.CodeAnalysis.DisallowNull]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public PieceCheck[]? Inspection { get; init; }
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public AddPartBinLock? LockBin { get; init; }
    [System.Diagnostics.CodeAnalysis.DisallowNull]
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)]
    public StockNotes? StockNotes { get; init; }

    protected override bool Valid() => ValidParent && ExpectedRevision <= int.MaxValue - (DraftPrice is null ? 2 : 3) &&
        CatalogId != Guid.Empty && CatalogRevision > 0 && LocationId != Guid.Empty && Text(ConfirmedLocationCode, 48) &&
        ValidQuantity(Quantity) && ReceiptPrecision.ValidCost(AmountScaleVersion, ItemCostMinor) && (Reference is null || Text(Reference, 64)) &&
        (IntakeConfirmation is null || (IntakeConfirmation.Valid && IntakeConfirmation.CatalogId == CatalogId &&
            IntakeConfirmation.CatalogRevision == CatalogRevision)) &&
        (IntakeLabel is null || (IntakeLabel.Valid && IntakeLabel.CatalogId == CatalogId && IntakeLabel.CatalogRevision == CatalogRevision)) &&
        (LockBin is null || LockBin.ExpectedVersion is >= 0 and < int.MaxValue) &&
        (StockNotes is null || StockNotes.Valid) &&
        (Inspection is null || (Quantity == 1 && PieceCheck.ValidList(Inspection) &&
            Inspection.All(x => x.Required == x.Present) && IntakeConfirmation?.Scale is null)) &&
        (DraftPrice is null || (DraftPrice.UnitPriceMinor > 0 && Money(DraftPrice.UnitPriceMinor) && CurrencyCode(DraftPrice.Currency)));
}

internal sealed record AddPartReceipt(Guid CommandId, Guid CorrelationId, Guid PurchaseId, int PurchaseRevision,
    Guid DeliveryId, Guid PlacementId, Guid? OfferId);
internal sealed record AddPartBin(LocationRow Location, long MatchingQuantity, long PhysicalQuantity, long? PieceLimit, long? RemainingQuantity,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] StorageCheck? Fit = null);
internal sealed record AddPartBins(DateTime AsOf, IReadOnlyList<AddPartBin> Bins);

internal sealed partial class Receiving
{
    private static Fault AddPartMissing() => new(404, "add_part_receipt_missing", "No Add Part receipt was recorded for this command.");

    // The server's original correlation ID is new for every accepted command and unknown to the caller
    // before commit. It also anchors the child journal IDs, so a recovered receipt needs no side table.
    private static Guid AddPartChild(Guid correlation, string operation)
    {
        var hash = SHA256.HashData(Encoding.ASCII.GetBytes($"brickvault/receiving/add-part/{correlation:D}/{operation}"));
        hash[6] = (byte)((hash[6] & 0x0f) | 0x80); // Custom UUID version 8.
        hash[8] = (byte)((hash[8] & 0x3f) | 0x80);
        return new Guid(hash.AsSpan(0, 16), bigEndian: true);
    }

    public async Task<AddPartReceipt> SaveAddPart(AddPartCommand request, Guid correlation, bool priceScaleSupported,
        IntakeStations stations, Guid workspaceId, CancellationToken token)
    {
        request.Validate();
        var digest = request.Digest();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, request.CommandId, digest, token) is { } replay)
            return await AddPartReadback(connection, tx, replay, digest, token) ?? throw new InvalidOperationException();

        var deliver = new DeliveryCommand
        {
            CommandId = request.CommandId, PurchaseId = request.PurchaseId, ExpectedRevision = request.ExpectedRevision,
            CatalogId = request.CatalogId, Quantity = request.Quantity, ItemCostMinor = request.ItemCostMinor,
            AmountScaleVersion = request.AmountScaleVersion, StockNotes = request.StockNotes,
            Reference = request.Reference ?? $"INTAKE-{request.CommandId:N}"
        };
        if (request.SetContents is { } contents) deliver = deliver with { SetContents = contents };
        if (request.IntakeConfirmation is { } proof) deliver = deliver with { IntakeConfirmation = proof };
        if (request.IntakeLabel is { } label) deliver = deliver with { IntakeLabel = label };
        var delivery = await SaveWithin(connection, tx, deliver, digest, correlation, priceScaleSupported, stations, workspaceId, token,
            extendedFromUnitCost: true);
        var putaway = new PutawayCommand
        {
            CommandId = AddPartChild(correlation, "putaway"), PurchaseId = request.PurchaseId, ExpectedRevision = delivery.Revision,
            DeliveryId = delivery.EntityId, CatalogId = request.CatalogId, ConfirmedCatalogRevision = request.CatalogRevision,
            LocationId = request.LocationId, ConfirmedLocationCode = request.ConfirmedLocationCode, Quantity = request.Quantity
        };
        if (request.SetContents is { } placementContents) putaway = putaway with { SetContents = placementContents };
        // Children belong to the grouped request. An otherwise identical standalone write cannot replay their journal rows.
        var placement = await SaveWithin(connection, tx, putaway, digest, Guid.NewGuid(), priceScaleSupported,
            stations, workspaceId, token);
        if (request.Inspection is { } inspection)
            await RecordInspection(connection,tx,delivery.EntityId,request.CatalogId,request.CatalogRevision,inspection,null,true,token);
        if (request.LockBin is { } requested)
        {
            var binLock = new BinLockCommand
            {
                CommandId = AddPartChild(correlation, "bin-lock"), ExpectedVersion = requested.ExpectedVersion,
                LocationId = request.LocationId, CatalogId = request.CatalogId, CatalogRevision = request.CatalogRevision
            };
            await BinLocks.SaveWithin(connection, tx, binLock, digest, Guid.NewGuid(), token);
        }
        Receipt? offer = null;
        if (request.DraftPrice is { } price)
        {
            var draft = new OfferCommand
            {
                CommandId = AddPartChild(correlation, "offer"), PurchaseId = request.PurchaseId, ExpectedRevision = placement.Revision,
                CatalogId = request.CatalogId, UnitPriceMinor = price.UnitPriceMinor, Currency = price.Currency,
                Backing = [new BackingRow(placement.EntityId, request.Quantity)]
            };
            if (request.SetContents is { } draftContents) draft = draft with { SetContents = draftContents };
            offer = await SaveWithin(connection, tx, draft, digest, Guid.NewGuid(), priceScaleSupported, stations, workspaceId, token);
        }
        await CommitReceiving(tx, token);
        return new(request.CommandId, correlation, request.PurchaseId, offer?.Revision ?? placement.Revision,
            delivery.EntityId, placement.EntityId, offer?.EntityId);
    }

    public async Task<AddPartReceipt> AddPartReceiptFor(Guid commandId, CancellationToken token)
    {
        if (commandId == Guid.Empty) throw AddPartMissing();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var delivery = (await Rows(connection, tx, """
            SELECT entity_id,revision,kind,correlation_id,digest FROM brickvault.commands WHERE command_id=$1 AND kind='delivery'
            """, row => (Receipt: new Receipt(commandId, row.GetGuid(0), row.GetInt32(1), row.GetString(2), row.GetGuid(3)),
                Digest: row.GetFieldValue<byte[]>(4)), token, commandId)).SingleOrDefault();
        return delivery.Receipt is not null && await AddPartReadback(connection, tx, delivery.Receipt, delivery.Digest, token) is { } saved
            ? saved : throw AddPartMissing();
    }

    private static async Task<AddPartReceipt?> AddPartReadback(NpgsqlConnection connection, NpgsqlTransaction tx, Receipt delivery,
        byte[] digest, CancellationToken token) => (await Rows(connection, tx, """
            SELECT d.purchase_id,CASE WHEN o.id IS NULL THEN p_receipt.revision ELSE o_receipt.revision END,p.id,o.id
            FROM brickvault.deliveries d
            JOIN brickvault.placements p ON p.delivery_id=d.id AND p.purchase_id=d.purchase_id AND p.command_id=$3
            JOIN brickvault.commands p_receipt ON p_receipt.command_id=p.command_id AND p_receipt.kind='putaway'
                AND p_receipt.entity_id=p.id AND p_receipt.revision=$5+1 AND p_receipt.digest=$6
            LEFT JOIN brickvault.commands o_receipt ON o_receipt.command_id=$4 AND o_receipt.kind='offer'
                AND o_receipt.revision=$5::bigint+2 AND o_receipt.digest=$6
            LEFT JOIN brickvault.offers o ON o.purchase_id=d.purchase_id AND o.command_id=o_receipt.command_id AND o.id=o_receipt.entity_id
            WHERE d.id=$1 AND d.command_id=$2
            """, row => new AddPartReceipt(delivery.CommandId, delivery.CorrelationId, row.GetGuid(0), row.GetInt32(1),
                delivery.EntityId, row.GetGuid(2), Optional<Guid>(row, 3)), token, delivery.EntityId, delivery.CommandId,
            AddPartChild(delivery.CorrelationId, "putaway"), AddPartChild(delivery.CorrelationId, "offer"), delivery.Revision, digest)).SingleOrDefault();

    public async Task<AddPartBins> SuggestAddPartBins(Guid catalogId, int catalogRevision, int quantity, int limit, CancellationToken token, bool includeFit = false)
    {
        if (catalogId == Guid.Empty || catalogRevision <= 0 || quantity is < 1 or > 1_000_000 || limit is < 1 or > 25)
            throw new Fault(400, "invalid_add_part_suggestion", "Choose a current catalog item, a quantity, and up to 25 bin suggestions.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        await using var item = Query(connection, tx, """
            SELECT 1 FROM brickvault.catalog WHERE id=$1 AND revision=$2 AND integration_eligible
            """, catalogId, catalogRevision);
        if (await item.ExecuteScalarAsync(token) is null)
            throw Rejected("catalog_reconfirmation_required", "Review the current catalog identity before choosing a destination.");
        var bins = await Rows(connection, tx, """
            WITH eligible AS MATERIALIZED (
                SELECT * FROM brickvault.storage_candidates($1,$2,$3,NULL) WHERE allowed
            )
            SELECT bin_id,bin_revision,code,name,matching,occupied,piece_limit,remaining,
                allowed,verified,projected_fill,score,reasons,current_fill
            FROM eligible
            WHERE NOT oversized OR NOT EXISTS (SELECT FROM eligible WHERE NOT oversized AND verified)
            ORDER BY verified DESC,score DESC,(matching>0) DESC,same_part DESC,cabinet_match DESC,
                (remaining IS NOT NULL) DESC,sort_rank NULLS LAST,code,name,bin_id
            LIMIT least($4,coalesce((SELECT result_count FROM brickvault.storage_policies ORDER BY version DESC LIMIT 1),5))
            """, row => new AddPartBin(new LocationRow(row.GetGuid(0), row.GetInt32(1), row.GetString(2), row.GetString(3)),
                row.GetInt64(4), row.GetInt64(5), Optional<long>(row, 6), Optional<long>(row, 7),
                includeFit ? StorageRules.Fit(row, 8) : null), token, catalogId, catalogRevision, quantity, limit);
        return new(asOf, bins);
    }
}
