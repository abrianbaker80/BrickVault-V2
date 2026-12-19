using System.Data;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record PieceCheck(
    [property: JsonRequired] Guid CatalogId, [property: JsonRequired] int CatalogRevision,
    [property: JsonRequired] int Required, [property: JsonRequired] int Present,
    [property: JsonRequired] int Missing, [property: JsonRequired] int Damaged, [property: JsonRequired] int Wrong,
    [property: JsonRequired] Guid? AlternateId, [property: JsonRequired] int? AlternateRevision)
{
    internal static bool ValidList(PieceCheck[]? rows) => rows is { Length: >= 1 and <= 64 } &&
        rows.All(x => x is { Valid: true }) &&
        rows.Select(x => x.CatalogId).Distinct().Count() == rows.Length &&
        rows.Select(x => x.EffectiveId).Distinct().Count() == rows.Length;

    internal Guid EffectiveId => AlternateId ?? CatalogId;
    internal bool Valid => CatalogId != Guid.Empty && CatalogRevision > 0 &&
        (AlternateId is null ? AlternateRevision is null :
            AlternateId != Guid.Empty && AlternateId != CatalogId && AlternateRevision > 0) &&
        Required is >= 1 and <= 100 && Present >= 0 && Missing >= 0 && Damaged >= 0 && Wrong >= 0 &&
        (long)Present + Missing + Damaged + Wrong <= Required;
}

internal sealed record FigureBagCommand : PurchaseChange
{
    [JsonIgnore] public override string Kind => "figure-bag";
    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    [JsonConverter(typeof(ItemCostJson))]
    public required decimal? ItemCostMinor { get; init; }
    public int? AmountScaleVersion { get; init; }
    public StockNotes? StockNotes { get; init; }
    public IntakeDeliveryConfirmation? IntakeConfirmation { get; init; }
    public required string? HoldingLocation { get; init; }
    public required PieceCheck[] Inspection { get; init; }
    public required bool Confirmed { get; init; }
    protected override bool Valid() => ValidParent && Confirmed && CatalogId != Guid.Empty && CatalogRevision > 0 &&
        ReceiptPrecision.ValidCost(AmountScaleVersion, ItemCostMinor) &&
        (StockNotes is null || (StockNotes.Valid && StockNotes.Grade != "New: Never Assembled")) &&
        (IntakeConfirmation is null || (IntakeConfirmation.Valid && IntakeConfirmation.CatalogId == CatalogId &&
            IntakeConfirmation.CatalogRevision == CatalogRevision && IntakeConfirmation.Scale is null)) &&
        (HoldingLocation is null || Text(HoldingLocation, 80)) && PieceCheck.ValidList(Inspection) &&
        Inspection.Any(x => x.Required != x.Present);
}

internal sealed record InspectedPiece(PieceCheck Check, CatalogRow Part, CatalogRow? Alternate);
internal sealed record FigureResult(Guid CommandId, Guid CorrelationId, Guid DeliveryId, string Reference,
    Guid? OutputDeliveryId, Guid? PlacementId, decimal? ItemCostMinor);
internal sealed record FigureBag(Guid DeliveryId, Guid CommandId, string Reference, Guid PurchaseId, int PurchaseRevision,
    string PurchaseReference, string Currency, decimal? ItemCostMinor, string? HoldingLocation, DateTime ReceivedAt,
    CatalogRow Figure, InspectedPiece[] Inspection, StockNotes? StockNotes, FinishedFigure? Completed);
internal sealed record FinishedFigure(Guid CommandId, Guid DeliveryId, Guid PlacementId, string LocationCode,
    decimal? ItemCostMinor, DateTime CompletedAt, FigureReplacement[] Replacements);
internal sealed record FigureSource(Guid PositionId, Guid CatalogId, int CatalogRevision, Guid PurchaseId, int PurchaseRevision,
    string PurchaseReference, string Reference, string Currency, string LocationCode, int FreeQuantity);
internal sealed record FigureBoard(IReadOnlyList<FigureBag> Bags, IReadOnlyList<FigureSource> Sources);

internal sealed partial class Receiving
{
    private static Fault FigureCatalog() => Rejected("figure_catalog", "Review the current figure and each piece before saving this inspection.");
    private static Fault FigureConflict() => Rejected("figure_conflict", "The bag or selected stock changed. Refresh Awaiting Parts and review your choices.");

    private static async Task<Dictionary<Guid, CatalogRow>> FigureCatalogs(NpgsqlConnection c, NpgsqlTransaction tx,
        Guid id, int revision, IEnumerable<Guid> pieces, CancellationToken token)
    {
        var ids = pieces.Append(id).Distinct().ToArray();
        var items = (await Rows(c, tx, """
            SELECT id,revision,item_type,item_number,variant,name,color_id,color_state,condition,completeness,source,
                license,mapping,integration_eligible FROM brickvault.catalog
            WHERE id=ANY($1) AND integration_eligible ORDER BY id FOR SHARE
            """, r => References.ReadCatalog(r,0), token, ids)).ToDictionary(x => x.Id);
        if (items.Count != ids.Length || items[id] is not { ItemType: "minifigure" } figure || figure.Revision != revision || figure.Completeness == "incomplete" ||
            items.Values.Any(x => x.Id != id && (x.ItemType != "part" || x.Completeness == "incomplete" || x.ColorState != "known" || x.ColorId is null ||
                (figure.Condition == "new" && x.Condition != "new")))) throw FigureCatalog();
        return items;
    }

    public async Task<FigureResult> SaveFigureBag(FigureBagCommand request, Guid correlation, bool scaleSupported,
        IntakeStations stations, Guid workspaceId, CancellationToken token)
    {
        request.Validate();
        var digest = request.Digest();
        await using var c = await db.OpenConnectionAsync(token);
        await using var tx = await c.BeginTransactionAsync(token);
        await Migration.CheckWithin(c, tx, token);
        if (await CommandJournal.Replay(c, tx, request.CommandId, digest, token) is { } replay)
            return await FigureReadback(c, tx, replay.CommandId, token);
        var receipt = new DeliveryCommand
        {
            CommandId = request.CommandId, PurchaseId = request.PurchaseId, ExpectedRevision = request.ExpectedRevision,
            Reference = "MF-" + correlation.ToString("N")[..12].ToUpperInvariant(), Quantity = 1, CatalogId = request.CatalogId,
            ItemCostMinor = request.ItemCostMinor, AmountScaleVersion = request.AmountScaleVersion, StockNotes = request.StockNotes
        };
        if (request.IntakeConfirmation is { } proof) receipt = receipt with { IntakeConfirmation = proof };
        var saved = await SaveWithin(c, tx, receipt, digest, correlation, scaleSupported, stations, workspaceId, token,
            extendedFromUnitCost: true);
        await RecordInspection(c, tx, saved.EntityId, request.CatalogId, request.CatalogRevision,
            request.Inspection, request.HoldingLocation, false, token);
        var result = await FigureReadback(c, tx, saved.CommandId, token);
        await CommitReceiving(tx, token);
        return result;
    }

    private static async Task RecordInspection(NpgsqlConnection c, NpgsqlTransaction tx, Guid deliveryId,
        Guid catalogId, int revision, PieceCheck[] checks, string? holding, bool placed, CancellationToken token)
    {
        var catalog = await FigureCatalogs(c, tx, catalogId, revision,
            checks.SelectMany(x => new[] { x.CatalogId, x.EffectiveId }), token);
        var recorded = checks.Select(x =>
        {
            var part = catalog[x.CatalogId];
            var alt = x.AlternateId is { } key ? catalog[key] : null;
            if (part.Id == catalogId || alt?.Id == catalogId || part.Revision != x.CatalogRevision ||
                alt?.Revision != x.AlternateRevision) throw FigureCatalog();
            return new InspectedPiece(x, part, alt);
        }).ToArray();
        await using var bag = Query(c, tx, """
            INSERT INTO brickvault.figure_bags(delivery_id,holding_location,inspection,placed_directly) VALUES ($1,$2,$3::jsonb,$4)
            """, deliveryId, Nullable(NpgsqlDbType.Text,holding), JsonSerializer.Serialize(recorded, Wire.Json),placed);
        await bag.ExecuteNonQueryAsync(token);
    }

    private static async Task<FigureResult> FigureReadback(NpgsqlConnection c, NpgsqlTransaction tx, Guid command, CancellationToken token) =>
        (await Rows(c, tx, """
            SELECT c.command_id,c.correlation_id,d.id,d.reference,o.id,p.id,
                CASE WHEN o.id IS NULL THEN d.item_cost_minor ELSE o.item_cost_minor END
            FROM brickvault.figure_bags b JOIN brickvault.deliveries d ON d.id=b.delivery_id
            LEFT JOIN brickvault.figure_repairs a ON a.bag_delivery_id=b.delivery_id AND a.command_id=$1
            LEFT JOIN brickvault.deliveries o ON o.id=a.output_delivery_id LEFT JOIN brickvault.placements p ON p.delivery_id=o.id
            JOIN brickvault.commands c ON c.command_id=$1 AND (d.command_id=c.command_id OR a.command_id=c.command_id)
            """, r => new FigureResult(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),Optional<Guid>(r,4),
                Optional<Guid>(r,5),Optional<decimal>(r,6)), token, command)).Single();

    public async Task<FigureBoard> AwaitingParts(CancellationToken token)
    {
        await using var c = await db.OpenConnectionAsync(token);
        await using var tx = await c.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(c, tx, token);
        var bags = await Rows(c, tx, """
            SELECT d.id,d.command_id,d.reference,d.purchase_id,p.revision,p.reference,p.currency,d.item_cost_minor,
                b.holding_location,a.occurred_at,b.recorded_figure,b.inspection,
                CASE WHEN b.placed_directly THEN d.command_id ELSE f.command_id END,o.id,
                placed.id,placed.location_code,o.item_cost_minor,done.occurred_at,coalesce(f.replacements,'[]'::jsonb),
                d.figure_grade,d.buyer_note,d.private_note
            FROM brickvault.figure_bags b JOIN brickvault.deliveries d ON d.id=b.delivery_id
            JOIN brickvault.purchases p ON p.id=d.purchase_id JOIN brickvault.audit a ON a.command_id=d.command_id
            LEFT JOIN brickvault.figure_repairs f ON f.bag_delivery_id=d.id
            LEFT JOIN brickvault.deliveries o ON o.id=CASE WHEN b.placed_directly THEN d.id ELSE f.output_delivery_id END
            LEFT JOIN brickvault.audit done ON done.command_id=o.command_id
            LEFT JOIN brickvault.placements placed ON placed.delivery_id=o.id
            ORDER BY a.occurred_at DESC,d.id
            """, r => new FigureBag(r.GetGuid(0),r.GetGuid(1),r.GetString(2),r.GetGuid(3),r.GetInt32(4),r.GetString(5),
                r.GetString(6),Optional<decimal>(r,7),r[8] as string,r.GetDateTime(9),
                JsonSerializer.Deserialize<CatalogRow>(r.GetString(10),Wire.Json)!,
                JsonSerializer.Deserialize<InspectedPiece[]>(r.GetString(11),Wire.Json)!,StockNotes.Read(r),
                r.IsDBNull(12) ? null : new FinishedFigure(r.GetGuid(12),r.GetGuid(13),r.GetGuid(14),r.GetString(15),
                    Optional<decimal>(r,16),r.GetDateTime(17),JsonSerializer.Deserialize<FigureReplacement[]>(r.GetString(18),Wire.Json)!)), token);
        var needed = bags.Where(b => b.Completed is null).SelectMany(b => b.Inspection)
            .Where(p => p.Check.Required != p.Check.Present).Select(p => p.Check.EffectiveId).Distinct().ToArray();
        var sources = needed.Length == 0 ? [] : await Rows(c, tx, """
            SELECT s.position_id,s.catalog_id,s.catalog_revision,s.purchase_id,s.purchase_revision,p.reference,d.reference,
                s.currency,s.location_code,s.free_quantity
            FROM brickvault.figure_sources s JOIN brickvault.purchases p ON p.id=s.purchase_id
            JOIN brickvault.deliveries d ON d.id=s.delivery_id
            WHERE s.catalog_id=ANY($1) AND s.free_quantity>0 ORDER BY s.location_code,d.reference,s.position_id
            """, r => new FigureSource(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetGuid(3),r.GetInt32(4),
                r.GetString(5),r.GetString(6),r.GetString(7),r.GetString(8),r.GetInt32(9)),token,needed);
        return new(bags,sources);
    }
}
