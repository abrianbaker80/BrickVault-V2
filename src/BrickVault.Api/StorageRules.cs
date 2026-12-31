using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal abstract record StorageChange
{
    public required Guid CommandId { get; init; }
    public required int ExpectedVersion { get; init; }
    internal abstract string Kind { get; }
    internal abstract bool Valid { get; }

    internal static bool Dimensions(decimal? length, decimal? width, decimal? height) =>
        length is null && width is null && height is null ||
        Millimeters(length) && Millimeters(width) && Millimeters(height);

    private static bool Millimeters(decimal? n) => n is >= 0.01m and <= 100000m && decimal.Round(n.Value, 2) == n;
}

internal sealed record StorageItemCommand : StorageChange
{
    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    public required decimal? LengthMm { get; init; }
    public required decimal? WidthMm { get; init; }
    public required decimal? HeightMm { get; init; }
    public required int LoosePercent { get; init; }
    public required int StackedPercent { get; init; }
    public required bool KeepUpright { get; init; }
    internal override string Kind => "storage-item";
    internal override bool Valid => CatalogId != Guid.Empty && CatalogRevision > 0 &&
        Dimensions(LengthMm, WidthMm, HeightMm) && LoosePercent is >= 1 and <= 100 && StackedPercent is >= 1 and <= 100;
}

internal sealed record StorageBinCommand : StorageChange
{
    public required Guid LocationId { get; init; }
    public required int LocationRevision { get; init; }
    public required string? Cabinet { get; init; }
    public required int? Drawer { get; init; }
    public required int? Slot { get; init; }
    public required int SortOrder { get; init; }
    public required string StorageType { get; init; }
    public required string Condition { get; init; }
    public required bool? MixParts { get; init; }
    public required bool? MixColors { get; init; }
    public required bool? MixConditions { get; init; }
    public required bool SeparateSpace { get; init; }
    public required int? SkuLimit { get; init; }
    public required decimal? LengthMm { get; init; }
    public required decimal? WidthMm { get; init; }
    public required decimal? HeightMm { get; init; }
    internal override string Kind => "storage-bin";
    internal override bool Valid => LocationId != Guid.Empty && LocationRevision > 0 &&
        (Cabinet is null || Cabinet.Length is >= 1 and <= 48 && Cabinet.Trim() == Cabinet && !Cabinet.Any(char.IsControl)) &&
        (Drawer is null && Slot is null || Cabinet is not null && Drawer is >= 1 and <= 999999 && Slot is >= 1 and <= 999999) &&
        SortOrder is >= 0 and <= 999999 && StorageType is "any" or "part" or "set" or "minifigure" or "container"
            or "part+minifigure" or "part+set" or "minifigure+set" or "part+minifigure+set" &&
        Condition is "any" or "new" or "used" && SkuLimit is null or >= 1 and <= 1000000 &&
        Dimensions(LengthMm, WidthMm, HeightMm);
}

internal sealed record StoragePolicyCommand : StorageChange
{
    public required int ResultCount { get; init; }
    public required bool Consolidate { get; init; }
    public required bool MixParts { get; init; }
    public required bool MixColors { get; init; }
    public required bool MixConditions { get; init; }
    public required int MaxFillPercent { get; init; }
    public required string PackingMode { get; init; }
    internal override string Kind => "storage-policy";
    internal override bool Valid => ResultCount is >= 1 and <= 10 && MaxFillPercent is >= 1 and <= 100 &&
        PackingMode is "loose" or "stacked";
}

internal sealed record StoragePolicy(Guid? CommandId, int Version, int ResultCount, bool Consolidate, bool MixParts,
    bool MixColors, bool MixConditions, int MaxFillPercent, string PackingMode);
internal sealed record StorageBin(Guid CommandId, int Version, Guid LocationId, int LocationRevision, string? Cabinet,
    int? Drawer, int? Slot, int SortOrder, string StorageType, string Condition, bool? MixParts, bool? MixColors,
    bool? MixConditions, bool SeparateSpace, int? SkuLimit, decimal? LengthMm, decimal? WidthMm, decimal? HeightMm);
internal sealed record StorageItem(Guid CommandId, int Version, Guid CatalogId, int CatalogRevision, decimal? LengthMm,
    decimal? WidthMm, decimal? HeightMm, int LoosePercent, int StackedPercent, bool KeepUpright);
internal sealed record StorageSnapshot(StoragePolicy Policy, List<StorageBin> Bins, List<StorageItem> Items);
internal sealed record StorageCheck(bool Allowed, bool Verified, decimal? ProjectedFill, int Score, string[] Reasons,
    decimal? CurrentFill);

internal sealed partial class StorageRules(NpgsqlDataSource db)
{
    internal const string RankedBinSuggestions = """
        SELECT bin_id,bin_revision,code,name,matching,occupied,piece_limit,remaining,
            allowed,verified,projected_fill,score,reasons,current_fill
        FROM eligible
        WHERE NOT oversized OR NOT EXISTS (SELECT FROM eligible WHERE NOT oversized AND verified)
        ORDER BY verified DESC,score DESC,(matching>0) DESC,same_part DESC,cabinet_match DESC,
            (remaining IS NOT NULL) DESC,sort_rank NULLS LAST,code,name,bin_id
        """;

    internal static AddPartBin ReadBinSuggestion(NpgsqlDataReader row, bool includeFit) => new(
        new LocationRow(row.GetGuid(0), row.GetInt32(1), row.GetString(2), row.GetString(3)),
        row.GetInt64(4), row.GetInt64(5), Optional<long>(row, 6), Optional<long>(row, 7),
        includeFit ? Fit(row, 8) : null);

    private const string PolicyFields = "command_id,version,result_count,consolidate,mix_parts,mix_colors,mix_conditions,max_fill_percent,packing_mode";
    private const string ItemFields = "command_id,version,catalog_id,catalog_revision,length_mm,width_mm,height_mm,loose_percent,stacked_percent,keep_upright";
    private const string BinFields = "command_id,version,location_id,location_revision,cabinet,drawer,slot,sort_order,storage_type,condition,mix_parts,mix_colors,mix_conditions,separate_space,sku_limit,length_mm,width_mm,height_mm";

    private static StoragePolicy Policy(NpgsqlDataReader r) => new(r.GetGuid(0), r.GetInt32(1), r.GetInt32(2),
        r.GetBoolean(3), r.GetBoolean(4), r.GetBoolean(5), r.GetBoolean(6), r.GetInt32(7), r.GetString(8));
    private static StorageItem Item(NpgsqlDataReader r) => new(r.GetGuid(0), r.GetInt32(1), r.GetGuid(2),
        r.GetInt32(3), Optional<decimal>(r, 4), Optional<decimal>(r, 5), Optional<decimal>(r, 6), r.GetInt32(7), r.GetInt32(8), r.GetBoolean(9));
    private static StorageBin Bin(NpgsqlDataReader r) => new(r.GetGuid(0), r.GetInt32(1), r.GetGuid(2), r.GetInt32(3),
        r.IsDBNull(4) ? null : r.GetString(4), Optional<int>(r, 5), Optional<int>(r, 6), r.GetInt32(7), r.GetString(8),
        r.GetString(9), Optional<bool>(r, 10), Optional<bool>(r, 11), Optional<bool>(r, 12), r.GetBoolean(13), Optional<int>(r, 14),
        Optional<decimal>(r, 15), Optional<decimal>(r, 16), Optional<decimal>(r, 17));
    internal static StorageCheck Fit(NpgsqlDataReader r, int offset) => new(r.GetBoolean(offset), r.GetBoolean(offset + 1),
        Optional<decimal>(r, offset + 2), r.GetInt32(offset + 3), r.GetFieldValue<string[]>(offset + 4),
        Optional<decimal>(r, offset + 5));

    private static async Task<StoragePolicy> CurrentPolicy(NpgsqlConnection connection, NpgsqlTransaction tx,
        CancellationToken token) =>
        (await Rows(connection, tx, $"""
            SELECT {PolicyFields} FROM brickvault.storage_policies ORDER BY version DESC LIMIT 1
            """, Policy, token)).SingleOrDefault() ?? new(null, 0, 5, true, true, true, true, 90, "loose");

    public async Task<StorageSnapshot> Snapshot(CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var policy = await CurrentPolicy(connection, tx, token);
        var bins = await Rows(connection, tx, $"""
            SELECT DISTINCT ON (location_id) {BinFields} FROM brickvault.storage_bins ORDER BY location_id,version DESC
            """, Bin, token);
        var items = await Rows(connection, tx, $"""
            SELECT DISTINCT ON (catalog_id) {ItemFields} FROM brickvault.storage_items ORDER BY catalog_id,version DESC
            """, Item, token);
        return new(policy, bins, items);
    }

    public async Task<StorageCheck> Check(Guid locationId, Guid catalogId, int catalogRevision, int quantity,
        CancellationToken token, int? reviewedCatalogRevision = null)
    {
        if (locationId == Guid.Empty || catalogId == Guid.Empty || catalogRevision <= 0 || quantity is < 1 or > 1000000)
            throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        if (reviewedCatalogRevision <= catalogRevision) throw Invalid();
        const string projection = "SELECT allowed,verified,projected_fill,score,reasons,current_fill FROM brickvault.";
        var candidates = reviewedCatalogRevision is int current
            ? await Rows(connection, tx, projection + "storage_candidates_for_draft($1,$2,$3,$4,NULL,0,'[]'::jsonb,$5)",
                r => Fit(r, 0), token, catalogId, catalogRevision, quantity, locationId, current)
            : await Rows(connection, tx, projection + "storage_candidates($1,$2,$3,$4)",
                r => Fit(r, 0), token, catalogId, catalogRevision, quantity, locationId);
        return candidates.SingleOrDefault()
            ?? throw new Fault(409, "storage_rule_stale", "Refresh the item and bin before checking this placement.");
    }

    public Task<(StoragePolicy Result, Guid Correlation)> Save(StoragePolicyCommand input, Guid correlation, CancellationToken token) =>
        Save(input, correlation, $"SELECT {PolicyFields} FROM brickvault.storage_policies WHERE command_id=$1", Policy, token);
    public Task<(StorageItem Result, Guid Correlation)> Save(StorageItemCommand input, Guid correlation, CancellationToken token) =>
        Save(input, correlation, $"SELECT {ItemFields} FROM brickvault.storage_items WHERE command_id=$1", Item, token);
    public Task<(StorageBin Result, Guid Correlation)> Save(StorageBinCommand input, Guid correlation, CancellationToken token) =>
        Save(input, correlation, $"SELECT {BinFields} FROM brickvault.storage_bins WHERE command_id=$1", Bin, token);

    private async Task<(T Result, Guid Correlation)> Save<T>(StorageChange input, Guid correlation, string readback,
        Func<NpgsqlDataReader, T> read, CancellationToken token)
    {
        if (input.CommandId == Guid.Empty || input.ExpectedVersion is < 0 or int.MaxValue || !input.Valid) throw Invalid();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(input.Kind + "\n" + JsonSerializer.Serialize(input, input.GetType(), Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var receipt = await CommandJournal.Replay(connection, tx, input.CommandId, digest, token);
        if (receipt is null)
        {
            receipt = new Receipt(input.CommandId, Guid.NewGuid(), input.ExpectedVersion + 1, input.Kind, correlation);
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using var insert = input switch
            {
                StoragePolicyCommand p => Query(connection, tx, $"""
                    INSERT INTO brickvault.storage_policies(id,{PolicyFields}) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    """, receipt.EntityId, input.CommandId, receipt.Revision, p.ResultCount, p.Consolidate, p.MixParts,
                    p.MixColors, p.MixConditions, p.MaxFillPercent, p.PackingMode),
                StorageItemCommand i => Query(connection, tx, $"""
                    INSERT INTO brickvault.storage_items(id,{ItemFields}) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                    """, receipt.EntityId, input.CommandId, receipt.Revision, i.CatalogId, i.CatalogRevision,
                    Mm(i.LengthMm), Mm(i.WidthMm), Mm(i.HeightMm), i.LoosePercent, i.StackedPercent, i.KeepUpright),
                StorageBinCommand b => Query(connection, tx, $"""
                    INSERT INTO brickvault.storage_bins(id,{BinFields}) VALUES
                    ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
                    """, receipt.EntityId, input.CommandId, receipt.Revision, b.LocationId, b.LocationRevision,
                    Nullable(NpgsqlDbType.Text, b.Cabinet), Nullable(NpgsqlDbType.Integer, b.Drawer), Nullable(NpgsqlDbType.Integer, b.Slot),
                    b.SortOrder, b.StorageType, b.Condition, Nullable(NpgsqlDbType.Boolean, b.MixParts),
                    Nullable(NpgsqlDbType.Boolean, b.MixColors), Nullable(NpgsqlDbType.Boolean, b.MixConditions),
                    b.SeparateSpace, Nullable(NpgsqlDbType.Integer, b.SkuLimit), Mm(b.LengthMm), Mm(b.WidthMm), Mm(b.HeightMm)),
                _ => throw Invalid()
            };
            if (await insert.ExecuteNonQueryAsync(token) != 1) throw new InvalidOperationException();
        }
        var saved = (await Rows(connection, tx, readback, read, token, input.CommandId)).Single();
        await tx.CommitAsync(token);
        return (saved, receipt.CorrelationId);
    }

    private static NpgsqlParameter Mm(decimal? value) => Nullable(NpgsqlDbType.Numeric, value);
    private static Fault Invalid() => new(400, "invalid_storage_rule", "Review the item, bin, dimensions, limits and placement settings.");
}
