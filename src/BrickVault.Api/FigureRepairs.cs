using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FigureDonor([property: JsonRequired] Guid PositionId, [property: JsonRequired] Guid PurchaseId,
    [property: JsonRequired] int ExpectedRevision, [property: JsonRequired] string ConfirmedLocationCode, [property: JsonRequired] int Quantity);
internal sealed record FigureReplacement([property: JsonRequired] Guid CatalogId, [property: JsonRequired] int CatalogRevision,
    [property: JsonRequired] int Untracked, [property: JsonRequired] int Found, [property: JsonRequired] FigureDonor[] Sources);

internal sealed record FigureRepairCommand : PurchaseChange
{
    [JsonIgnore] public override string Kind => "figure-repair";
    public required Guid DeliveryId { get; init; }
    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    public required Guid LocationId { get; init; }
    public required string ConfirmedLocationCode { get; init; }
    public required FigureReplacement[] Replacements { get; init; }
    public required bool Verified { get; init; }

    protected override bool Valid()
    {
        if (!ValidParent || !Verified || DeliveryId == Guid.Empty || CatalogId == Guid.Empty || CatalogRevision < 1 ||
            LocationId == Guid.Empty || !Text(ConfirmedLocationCode,48) || Replacements is not { Length: >= 1 and <= 64 }) return false;
        HashSet<Guid> positions = [];
        foreach (var line in Replacements)
        {
            if (line is null || line.CatalogId == Guid.Empty || line.CatalogRevision < 1 || line.Untracked is < 0 or > 100 ||
                line.Found is < 0 or > 100 || line.Sources is not { Length: <= 100 }) return false;
            foreach (var donor in line.Sources)
                if (donor is null || donor.PositionId == Guid.Empty || !positions.Add(donor.PositionId) ||
                    donor.PurchaseId == Guid.Empty || donor.ExpectedRevision <= 0 || !Text(donor.ConfirmedLocationCode,48) ||
                    donor.Quantity is < 1 or > 100) return false;
        }
        return true;
    }
}

internal sealed partial class Receiving
{
    private static bool SameFigureItem(CatalogRow current, CatalogRow inspected) =>
        current.Id == inspected.Id && current.ItemNumber == inspected.ItemNumber && current.Source == inspected.Source &&
        current.Variant == inspected.Variant && current.ColorId == inspected.ColorId && current.ColorState == inspected.ColorState &&
        current.Condition == inspected.Condition && current.Completeness == inspected.Completeness && current.ItemType == inspected.ItemType;

    public async Task<FigureResult> FinishFigure(FigureRepairCommand request, Guid correlation, bool scaleSupported, CancellationToken token)
    {
        request.Validate();
        if (!scaleSupported) throw ReceiptPrecision.Upgrade();
        var digest = request.Digest();
        await using var c = await db.OpenConnectionAsync(token);
        await using var tx = await c.BeginTransactionAsync(token);
        await Migration.CheckWithin(c,tx,token);
        if (await CommandJournal.Replay(c,tx,request.CommandId,digest,token) is { } replay)
            return await FigureReadback(c,tx,replay.CommandId,token);

        // Every receipt under the same purchase shares a revision. Advance once per purchase in
        // PostgreSQL UUID order, even if several bins, the bag and a donor share one purchase.
        var expected = new Dictionary<Guid,int> { [request.PurchaseId] = request.ExpectedRevision };
        foreach (var donor in request.Replacements.SelectMany(r => r.Sources))
        {
            if (expected.TryGetValue(donor.PurchaseId,out var prior) && prior != donor.ExpectedRevision) throw FigureConflict();
            expected[donor.PurchaseId] = donor.ExpectedRevision;
        }
        var locked = await Rows(c,tx,"""
            SELECT id,revision FROM brickvault.purchases WHERE id=ANY($1) ORDER BY id FOR UPDATE
            """,r => (Id:r.GetGuid(0),Revision:r.GetInt32(1)),token,expected.Keys.ToArray());
        if (locked.Count != expected.Count || locked.Any(p => p.Revision != expected[p.Id])) throw FigureConflict();
        var bag = (await Rows(c,tx,"""
            SELECT b.recorded_figure,b.inspection,d.figure_grade
            FROM brickvault.figure_bags b JOIN brickvault.deliveries d ON d.id=b.delivery_id
            WHERE d.id=$1 AND d.purchase_id=$2 AND d.catalog_id=$3 AND NOT b.placed_directly
              AND NOT EXISTS (SELECT FROM brickvault.figure_repairs f WHERE f.bag_delivery_id=d.id)
            """, r => new { Figure = JsonSerializer.Deserialize<CatalogRow>(r.GetString(0),Wire.Json)!,
                Pieces = JsonSerializer.Deserialize<InspectedPiece[]>(r.GetString(1),Wire.Json)!,
                Grade = r[2] as string }, token, request.DeliveryId,request.PurchaseId,request.CatalogId))
            .SingleOrDefault() ?? throw FigureConflict();
        var catalog = await FigureCatalogs(c,tx,request.CatalogId,request.CatalogRevision,
            request.Replacements.Select(r => r.CatalogId),token);
        if (!SameFigureItem(catalog[request.CatalogId],bag.Figure) || request.Replacements.Length != bag.Pieces.Length)
            throw FigureCatalog();
        foreach (var (piece, replacement) in bag.Pieces.Zip(request.Replacements))
        {
            var inspected = piece.Alternate ?? piece.Part;
            var current = catalog[replacement.CatalogId];
            if (!SameFigureItem(current,inspected) || current.Revision != replacement.CatalogRevision) throw FigureCatalog();
            var check = piece.Check;
            var uncheckedCount = check.Required - check.Present - check.Wrong - check.Missing - check.Damaged;
            if (replacement.Found > uncheckedCount ||
                check.Present + replacement.Found + replacement.Untracked + replacement.Sources.Sum(s => s.Quantity) != check.Required)
                throw Rejected("figure_shortage", "Account for every missing, damaged, wrong or unchecked piece before completing the figure.");
        }
        if (bag.Grade == "New: Never Assembled" && request.Replacements.Any(x => x.Untracked != 0 || x.Sources.Length != 0))
            throw Rejected("figure_grade", "Review the condition grade before using replacement pieces.");

        await using (var advance = Query(c,tx,"UPDATE brickvault.purchases SET revision=revision+1 WHERE id=ANY($1)",expected.Keys.ToArray()))
            await advance.ExecuteNonQueryAsync(token);
        var repairId = Guid.NewGuid();
        var outputId = Guid.NewGuid();
        await CommandJournal.Append(c,tx,new(request.CommandId,outputId,request.ExpectedRevision+1,request.Kind,correlation),digest,"record-receiving",token);
        await using (var assembly = Query(c,tx,"""
            INSERT INTO brickvault.figure_repairs(id,bag_delivery_id,command_id,output_delivery_id,replacements,destination_location_id)
            VALUES ($1,$2,$3,$4,$5::jsonb,$6)
            """,repairId,request.DeliveryId,request.CommandId,outputId,JsonSerializer.Serialize(request.Replacements,Wire.Json),request.LocationId))
            await assembly.ExecuteNonQueryAsync(token);
        foreach (var line in request.Replacements)
        foreach (var source in line.Sources)
        {
            var input = Guid.NewGuid();
            var child = AddPartChild(correlation,"donor-" + source.PositionId.ToString("N"));
            await CommandJournal.Append(c,tx,new(child,input,source.ExpectedRevision+1,"figure-input",Guid.NewGuid()),digest,null,token);
            await using var consume = Query(c,tx,"""
                INSERT INTO brickvault.figure_inputs(id,repair_id,source_position_id,source_location_code,quantity,
                    catalog_id,catalog_revision,purchase_id,purchase_revision,command_id)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                """,input,repairId,source.PositionId,source.ConfirmedLocationCode,source.Quantity,line.CatalogId,
                line.CatalogRevision,source.PurchaseId,source.ExpectedRevision+1,child);
            await consume.ExecuteNonQueryAsync(token);
        }

        // The supplier receipt keeps its original cost. Every known slot goes to the finished layer.
        // Unknown shares never turn into free pieces. Untracked spares have no receipt to transfer.
        await using (var output = Query(c,tx,"""
            INSERT INTO brickvault.deliveries(id,command_id,purchase_id,reference,quantity,catalog_id,catalog_revision,
                item_cost_minor,item_cost_scale_verified,item_cost_extra_digits,figure_grade,buyer_note,private_note)
            SELECT $1,$2,d.purchase_id,$3,1,d.catalog_id,$4,
                totals.amount,totals.amount IS NOT NULL,
                CASE WHEN totals.amount IS NULL THEN 0 ELSE greatest(d.item_cost_extra_digits,totals.extra_digits) END,
                d.figure_grade,d.buyer_note,d.private_note
            FROM brickvault.deliveries d JOIN brickvault.financial_receipt_precision p ON p.delivery_id=d.id
            CROSS JOIN LATERAL (
                SELECT CASE WHEN count(*)=count(i.known_item_cost_minor) THEN
                    p.known_item_cost_minor+coalesce(sum(i.known_item_cost_minor),0) END AS amount,
                    max(source.item_cost_extra_digits) AS extra_digits
                FROM brickvault.figure_inputs i JOIN brickvault.deliveries source ON source.id=i.source_delivery_id
                WHERE i.repair_id=$5
            ) totals WHERE d.id=$6 AND (totals.amount IS NULL OR totals.amount<=100000000)
            """,outputId,request.CommandId,"REPAIRED-"+outputId.ToString("N"),request.CatalogRevision,repairId,request.DeliveryId))
            if (await output.ExecuteNonQueryAsync(token) != 1)
                throw Rejected("figure_cost", "The combined cost exceeds the supported receipt amount.");
        var placement = new PutawayCommand
        {
            CommandId = AddPartChild(correlation,"figure-putaway"), PurchaseId = request.PurchaseId,
            ExpectedRevision = request.ExpectedRevision+1, DeliveryId = outputId, CatalogId = request.CatalogId,
            ConfirmedCatalogRevision = request.CatalogRevision, LocationId = request.LocationId,
            ConfirmedLocationCode = request.ConfirmedLocationCode, Quantity = 1
        };
        await SaveWithin(c,tx,placement,digest,Guid.NewGuid(),scaleSupported,null,default,token);
        var result = await FigureReadback(c,tx,request.CommandId,token);
        await CommitReceiving(tx,token);
        return result;
    }
}
