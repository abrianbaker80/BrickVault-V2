using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal abstract record CatalogVisualCommand
{
    public required Guid CommandId { get; init; }
    public required Guid CatalogId { get; init; }
    public required int CatalogRevision { get; init; }
    public required int ExpectedVersion { get; init; }
    public required string Source { get; init; }
    public required string License { get; init; }

    // ECMAScript \s in the wire contract includes the byte-order mark. .NET Trim does not.
    protected static bool Text(string? value) => value is { Length: > 0 and <= 80 } &&
        value[0] != '\uFEFF' && value[^1] != '\uFEFF' && value == value.Trim() && !value.Any(char.IsControl);

    internal virtual void Validate()
    {
        if (CommandId == Guid.Empty || CatalogId == Guid.Empty || CatalogRevision <= 0 ||
            ExpectedVersion is < 0 or int.MaxValue || !Text(Source) || License is not ("operator-owned" or "permitted"))
            throw Fault.Invalid();
    }

    internal byte[] Digest(string kind) => SHA256.HashData(Encoding.UTF8.GetBytes(
        kind + "\n" + JsonSerializer.Serialize(this, GetType(), Wire.Json)));
}

internal sealed record CatalogVisualColorCommand : CatalogVisualCommand
{
    public required string? Name { get; init; }
    public required string? Rgb { get; init; }

    internal override void Validate()
    {
        base.Validate();
        if (Name is not null && !Text(Name)) throw Fault.Invalid();
        if (Rgb is not null && (Name is null || Rgb.Length != 7 || Rgb[0] != '#' ||
            Rgb.AsSpan(1).ContainsAnyExcept("0123456789ABCDEF"))) throw Fault.Invalid();
    }
}

internal sealed record CatalogVisualImageCommand : CatalogVisualCommand
{
    internal const int BodyLimit = 160 * 1024;
    private const int ByteCount = 160 * 160 * 3;
    public required string? Pixels { get; init; }

    internal byte[]? Decode()
    {
        if (Pixels is null) return null;
        var bytes = new byte[ByteCount];
        // The raster has no base64 padding. Checking both lengths rules out
        // whitespace, padding and any bytes before or after the pixels.
        if (Pixels.Length != ByteCount / 3 * 4 ||
            !Convert.TryFromBase64String(Pixels, bytes, out var written) || written != ByteCount)
            throw Fault.Invalid();
        return bytes;
    }
}

internal sealed record CatalogVisualColors(List<CatalogVisualColor> Colors);
internal sealed record CatalogVisualColor(string CatalogSource, int ColorId, int Version, string? Name, string? Rgb,
    string Source, string License, Guid CommandId);
internal sealed record CatalogVisualImage(Guid CatalogId, int CatalogRevision, int Version, string? Pixels,
    string? Source, string? License, Guid? CommandId);

internal sealed class CatalogVisuals(NpgsqlDataSource db)
{
    private const string ColorFields = "catalog_source,color_id,version,name,rgb,source,license,command_id";
    private const string ImageFields = "catalog_id,catalog_revision,version,pixels,source,license,command_id";

    private static CatalogVisualColor Color(NpgsqlDataReader r) => new(r.GetString(0), r.GetInt32(1), r.GetInt32(2),
        r.IsDBNull(3) ? null : r.GetString(3), r.IsDBNull(4) ? null : r.GetString(4), r.GetString(5), r.GetString(6), r.GetGuid(7));

    private static CatalogVisualImage Image(NpgsqlDataReader r) => new(r.GetGuid(0), r.GetInt32(1), r.GetInt32(2),
        r.IsDBNull(3) ? null : Convert.ToBase64String(r.GetFieldValue<byte[]>(3)), r.GetString(4), r.GetString(5), r.GetGuid(6));

    private static Fault IdentityChanged() => new(409, "catalog_visual_identity_changed",
        "Choose a current, confirmed catalog item with permitted rights for this reference.");

    public async Task<CatalogVisualColors> Colors(CancellationToken ct)
    {
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        return new(await Rows(conn, tx, $"""
            SELECT DISTINCT ON (catalog_source,color_id) {ColorFields}
            FROM brickvault.catalog_visual_colors v
            WHERE EXISTS (SELECT FROM brickvault.catalog c WHERE c.source=v.catalog_source AND c.color_id=v.color_id
                AND c.integration_eligible AND c.item_type='part' AND c.color_state='known')
            ORDER BY catalog_source,color_id,version DESC
            """, Color, ct));
    }

    public async Task<CatalogVisualImage> ReadImage(Guid catalogId, int revision, CancellationToken ct)
    {
        if (catalogId == Guid.Empty || revision < 1) throw Fault.Invalid();
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        await Identity(conn, tx, catalogId, revision, false, ct);
        return (await Rows(conn, tx, $"""
            SELECT {ImageFields} FROM brickvault.catalog_visual_images
            WHERE catalog_id=$1 AND catalog_revision=$2 ORDER BY version DESC LIMIT 1
            """, Image, ct, catalogId, revision)).SingleOrDefault() ?? new(catalogId, revision, 0, null, null, null, null);
    }

    private static async Task<(string Source, int? Color)> Identity(NpgsqlConnection conn, NpgsqlTransaction tx,
        Guid id, int revision, bool forColor, CancellationToken ct)
    {
        await using var query = Query(conn, tx, """
            SELECT source,color_id FROM brickvault.catalog
            WHERE id=$1 AND revision=$2 AND integration_eligible AND item_type IN ('part','minifigure','set')
              AND (NOT $3 OR (item_type='part' AND color_state='known')) FOR SHARE
            """, id, revision, forColor);
        await using var row = await query.ExecuteReaderAsync(ct);
        if (!await row.ReadAsync(ct)) throw IdentityChanged();
        return (row.GetString(0), Optional<int>(row, 1));
    }

    public Task<(CatalogVisualColor Result, Guid Correlation)> Save(CatalogVisualColorCommand input, Guid correlation, CancellationToken ct) =>
        Write(input, "catalog-visual-color", correlation, ct,
            $"SELECT {ColorFields} FROM brickvault.catalog_visual_colors WHERE command_id=$1", Color);

    public Task<(CatalogVisualImage Result, Guid Correlation)> Save(CatalogVisualImageCommand input, Guid correlation, CancellationToken ct) =>
        Write(input, "catalog-visual-image", correlation, ct,
            $"SELECT {ImageFields} FROM brickvault.catalog_visual_images WHERE command_id=$1", Image);

    private async Task<(T Result, Guid Correlation)> Write<T>(CatalogVisualCommand input, string kind, Guid correlation,
        CancellationToken ct, string savedQuery, Func<NpgsqlDataReader, T> read)
    {
        input.Validate();
        var pixels = (input as CatalogVisualImageCommand)?.Decode();
        var digest = input.Digest(kind);
        await using var conn = await db.OpenConnectionAsync(ct);
        await using var tx = await conn.BeginTransactionAsync(ct);
        await Migration.CheckWithin(conn, tx, ct);
        var receipt = await CommandJournal.Replay(conn, tx, input.CommandId, digest, ct);
        if (receipt is null)
        {
            var identity = await Identity(conn, tx, input.CatalogId, input.CatalogRevision, input is CatalogVisualColorCommand, ct);
            receipt = new(input.CommandId, Guid.NewGuid(), input.ExpectedVersion + 1, kind, correlation);
            // Different catalog rows can share a source and color. The unique
            // version key arbitrates concurrent saves even across those rows.
            await using var insert = input is CatalogVisualColorCommand color
                ? Query(conn, tx, """
                    INSERT INTO brickvault.catalog_visual_colors
                        (id,command_id,catalog_id,catalog_revision,version,source,license,catalog_source,color_id,name,rgb)
                    SELECT $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11
                    WHERE $5-1=COALESCE((SELECT max(version) FROM brickvault.catalog_visual_colors
                        WHERE catalog_source=$8 AND color_id=$9),0)
                    ON CONFLICT (catalog_source,color_id,version) DO NOTHING
                    """, receipt.EntityId, input.CommandId, input.CatalogId, input.CatalogRevision, receipt.Revision,
                    input.Source, input.License, identity.Source, identity.Color ?? throw IdentityChanged(),
                    Nullable(NpgsqlDbType.Text, color.Name), Nullable(NpgsqlDbType.Text, color.Rgb))
                : Query(conn, tx, """
                    INSERT INTO brickvault.catalog_visual_images
                        (id,command_id,catalog_id,catalog_revision,version,source,license,pixels)
                    SELECT $1,$2,$3,$4,$5,$6,$7,$8
                    WHERE $5-1=COALESCE((SELECT max(version) FROM brickvault.catalog_visual_images
                        WHERE catalog_id=$3 AND catalog_revision=$4),0)
                    ON CONFLICT (catalog_id,catalog_revision,version) DO NOTHING
                    """, receipt.EntityId, input.CommandId, input.CatalogId, input.CatalogRevision, receipt.Revision,
                    input.Source, input.License, Nullable(NpgsqlDbType.Bytea, pixels));
            if (await insert.ExecuteNonQueryAsync(ct) != 1)
                throw new Fault(409, "catalog_visual_stale", "Reload the current catalog reference before saving another version.");
            await CommandJournal.Append(conn, tx, receipt, digest, null, ct);
        }
        // A retry returns its own immutable version, even after a later clear
        // or a change to the catalog item's source, revision or eligibility.
        var saved = (await Rows(conn, tx, savedQuery, read, ct, input.CommandId)).Single();
        await tx.CommitAsync(ct);
        return (saved, receipt.CorrelationId);
    }
}
