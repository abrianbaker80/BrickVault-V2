using System.Data;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record StockPartOutBinOutput([property: JsonRequired] Guid LocationId,
    [property: JsonRequired] Guid CatalogId, [property: JsonRequired] int CatalogRevision, [property: JsonRequired] int Quantity);

internal sealed record StockPartOutBinRequest([property: JsonRequired] Guid SourcePositionId,
    [property: JsonRequired] int ExpectedRevision, [property: JsonRequired] int Quantity, [property: JsonRequired] Guid CatalogId,
    [property: JsonRequired] int CatalogRevision, [property: JsonRequired] int Incoming,
    [property: JsonRequired] StockPartOutBinOutput[] Assigned)
{
    internal const int MaxRequestBodyBytes = 512 * 1024;

    internal void Validate()
    {
        if (SourcePositionId == Guid.Empty || ExpectedRevision < 1 || Quantity is < 1 or > 1_000_000 ||
            CatalogId == Guid.Empty || CatalogRevision < 1 || Incoming is < 1 or > 1_000_000 ||
            Assigned is not { Length: <= 1_999 } || Assigned.Any(row => row is null || row.LocationId == Guid.Empty ||
                row.CatalogId == Guid.Empty || row.CatalogRevision < 1 || row.Quantity is < 1 or > 1_000_000) ||
            Assigned.Sum(row => (long)row.Quantity) + Incoming > 1_000_000)
            throw new Fault(400, "invalid_stock_part_out", "Choose a current source, an output and bounded assigned quantities.");
    }
}

internal sealed partial class StockPartOuts
{
    private sealed record SourceStock(StockRegisterRow Position, int Revision, bool Shortage, int Held, DateTime AsOf, int Buyer)
    {
        public int Available => Shortage ? 0 :
            Position.Layer.Quantity - Held - Position.Layer.BackedQuantity - Position.Layer.QuarantinedQuantity.GetValueOrDefault();
    }

    private static async Task<SourceStock> ReadSource(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid positionId, CancellationToken token)
    {
        var positions = await Rows(connection, tx, "SELECT " + PositionRows.RegisterSelect +
            ",transaction_timestamp() AS read_at," + BuyerStockProjection.Select + "\n" + PositionRows.RegisterFrom + "\nWHERE p.id=$1",
            row => new SourceStock(PositionRows.ReadRegister(row, true), row.GetInt32(29), row.GetBoolean(31), row.GetInt32(32),
                row.GetDateTime(row.GetOrdinal("read_at")), row.GetInt32(row.GetOrdinal("buyer_reserved_quantity"))), token, positionId);
        return positions.SingleOrDefault() ?? throw new Fault(404, "unknown_position", "No stock position has that identifier.");
    }

    public async Task<AddPartBins> SuggestBins(StockPartOutBinRequest input, CancellationToken token)
    {
        input.Validate();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await BeginRead(connection, tx, token);
        var source = await ReadSource(connection, tx, input.SourcePositionId, token);
        if (source.Revision != input.ExpectedRevision) throw Fault.Conflict();
        if (source.Shortage) throw new Fault(409, "stock_shortage_open", "Review the open shortage before consuming this stock.");
        if (input.Quantity > source.Available)
            throw new Fault(409, "part_out_amount", "Choose available uncommitted source stock.");

        var sourceCatalogId = source.Position.Layer.CatalogId;
        var sameQuantity = input.Assigned.Where(row => row.CatalogId == sourceCatalogId).Sum(row => row.Quantity);
        if (sameQuantity + (input.CatalogId == sourceCatalogId ? input.Incoming : 0) > input.Quantity)
            throw new Fault(409, "part_out_identity_gain", "Outputs with the same catalog identity as the input cannot exceed the input quantity.");

        // Retained outputs occupy the bin too. Integration eligibility governs disposition, not the physical fit of an exact identity.
        var assigned = JsonSerializer.Serialize(input.Assigned, Wire.Json);
        await using var item = Query(connection, tx, """
            WITH items AS (
                SELECT $1::uuid AS id,$2::integer AS revision
                UNION SELECT a."catalogId",a."catalogRevision"
                FROM jsonb_to_recordset($3) AS a("catalogId" uuid,"catalogRevision" integer)
            )
            SELECT 1 FROM items i WHERE NOT EXISTS (
                SELECT FROM brickvault.catalog c WHERE c.id=i.id AND c.revision=i.revision
            ) LIMIT 1
            """, input.CatalogId, input.CatalogRevision, Nullable(NpgsqlDbType.Jsonb, assigned));
        if (await item.ExecuteScalarAsync(token) is not null)
            throw new Fault(409, "part_out_catalog", "Review the current output identities before choosing a destination.");

        // A candidate cannot fix a bad assignment elsewhere. Check the fixed placements once,
        // then check affected siblings again with the selected output in their bin.
        var bins = await Rows(connection, tx, """
            WITH by_bin AS MATERIALIZED (
                SELECT a."locationId" AS location_id,jsonb_agg(to_jsonb(a)) AS assigned
                FROM jsonb_to_recordset($6) AS a("locationId" uuid,"catalogId" uuid,"catalogRevision" integer,quantity integer)
                GROUP BY a."locationId"
            ), siblings AS MATERIALIZED (
                SELECT DISTINCT d.location_id,a."catalogId" AS id,a."catalogRevision" AS revision
                FROM by_bin d CROSS JOIN LATERAL
                    jsonb_to_recordset(d.assigned) AS a("catalogId" uuid,"catalogRevision" integer)
            ), eligible AS MATERIALIZED (
                SELECT candidate.*
                FROM brickvault.storage_candidates_for_draft($1,$2,$3,NULL,$4,$5,$6) candidate
                WHERE candidate.allowed AND NOT EXISTS (
                    SELECT FROM siblings s JOIN by_bin d USING (location_id)
                    WHERE NOT EXISTS (
                        SELECT FROM brickvault.storage_candidates_for_draft(s.id,s.revision,0,d.location_id,$4,$5,d.assigned) fit
                        WHERE fit.allowed
                    )
                ) AND NOT EXISTS (
                    SELECT FROM siblings s JOIN by_bin d USING (location_id)
                    WHERE d.location_id=candidate.bin_id AND NOT EXISTS (
                        SELECT FROM brickvault.storage_candidates_for_draft(s.id,s.revision,0,d.location_id,$4,$5,
                            d.assigned || jsonb_build_array(jsonb_build_object(
                                'locationId',d.location_id,'catalogId',$1::uuid,'catalogRevision',$2::integer,'quantity',$3::integer))) fit
                        WHERE fit.allowed
                    )
                )
            )
            """ + "\n" + StorageRules.RankedBinSuggestions + "\n" + """
            LIMIT coalesce((SELECT result_count FROM brickvault.storage_policies ORDER BY version DESC LIMIT 1),5)
            """, row => StorageRules.ReadBinSuggestion(row, true), token, input.CatalogId, input.CatalogRevision, input.Incoming,
            input.SourcePositionId, input.Quantity, Nullable(NpgsqlDbType.Jsonb, assigned));
        return new(source.AsOf, bins);
    }
}
