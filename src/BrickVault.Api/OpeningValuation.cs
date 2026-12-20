using System.Runtime.CompilerServices;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// Stream the same reconciled positions to Profitability, bin details and the
// bin CSV. Only the CSV needs the revision-matched, export-permitted catalog fields.
internal sealed record OpeningValuation(FinancialOpeningPosition Position, Guid CatalogId, int CatalogRevision,
    string? ExportCompleteness)
{
    internal static async IAsyncEnumerable<OpeningValuation> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        [EnumeratorCancellation] CancellationToken token, Guid? locationId = null)
    {
        // Bin details already checked the local admission roster. Other readers
        // can skip the valuation entirely if no opening was admitted.
        if (locationId is null)
        {
            await using var present = Query(connection, tx, "SELECT 1 FROM brickvault.opening_stock_scopes LIMIT 1");
            if (await present.ExecuteScalarAsync(token) is null) yield break;
        }
        // Check the declaration, net tote and parcel contents, and committed
        // handoffs. Scope each input before the full joins so a missing row on
        // either side still fails. A fully emptied position has no physical row.
        await using var command = Query(connection, tx, """
            WITH scope AS MATERIALIZED (SELECT * FROM brickvault.financial_opening_controls
                WHERE $1::uuid IS NULL OR location_id=$1),
            stock AS MATERIALIZED (SELECT * FROM brickvault.financial_opening_inventory
                WHERE $1::uuid IS NULL OR location_id=$1),
            bins AS MATERIALIZED (SELECT * FROM brickvault.physical_stock_positions
                WHERE origin='opening' AND ($1::uuid IS NULL OR location_id=$1))
            SELECT v.run_id,v.position_id,v.location_id,v.code,v.listing,v.item_number,v.color_id,v.condition_code,
                   v.currency,v.quantity,v.on_hand,v.shipped,v.build_units,v.customer_units,v.unclaimed_units,
                   v.unit_cost,v.recorded_cost,v.on_hand_cost,v.shipped_cost,coalesce(b.quantity,0),
                   s.catalog_id,s.catalog_revision,c.completeness,
                   s.position_id IS NOT NULL AND v.position_id IS NOT NULL AND
                   count(*) OVER (PARTITION BY s.run_id,s.position_id)=1 AND
                   (s.currency,s.unit_cost,s.recorded_cost,s.build_units,s.unclaimed_units,s.shipped)=
                       (v.currency,v.unit_cost,v.recorded_cost,v.build_units,v.unclaimed_units,v.shipped) AND
                   s.shipped_minor=v.shipped_cost*100 AND s.customer_units-s.shipped=v.customer_units AND
                   v.on_hand-s.in_custody=coalesce(b.quantity,0) AND
                   (b.position_id IS NULL OR (b.location_id,b.catalog_id,b.catalog_revision)=
                       (s.location_id,s.catalog_id,s.catalog_revision)) AS matched
            FROM scope s FULL JOIN stock v
                USING (run_id,position_id,location_id,listing,quantity,item_number,color_id,condition_code)
            FULL JOIN bins b ON b.position_id=s.position_id
            LEFT JOIN brickvault.catalog c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
                AND c.license IN ('operator-owned','permitted')
            ORDER BY v.code,v.item_number,v.listing,v.position_id
            """, Nullable(NpgsqlDbType.Uuid, locationId));
        await using var r = await command.ExecuteReaderAsync(token);
        while (await r.ReadAsync(token))
        {
            if (r.IsDBNull(23) || !r.GetBoolean(23)) throw Incomplete();
            var p = new FinancialOpeningPosition(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),
                r.GetString(4),r.GetString(5),r.GetInt32(6),r.GetString(7),r.GetString(8),r.GetInt32(9),
                r.GetInt32(10),r.GetInt32(11),r.GetInt32(12),r.GetInt32(13),r.GetInt32(14),r.GetDecimal(15),
                r.GetDecimal(16),r.GetDecimal(17),r.GetDecimal(18),r.GetInt32(19));
            if (p.OriginalQuantity <= 0 || p.BinQuantity < 0 || p.ShippedQuantity < 0 || p.BuildQuantity < 0 ||
                p.CustomerQuantity < 0 || p.UnclaimedQuantity < 0 || p.UnitCost < 0 ||
                p.BinQuantity > p.OpenQuantity || p.ReservedInBin < 0 ||
                p.OriginalQuantity != (long)p.OpenQuantity + p.ShippedQuantity ||
                p.OpenQuantity != (long)p.BuildQuantity + p.CustomerQuantity + p.UnclaimedQuantity ||
                p.OriginalItemCost != p.OriginalQuantity * p.UnitCost ||
                p.RemainingItemCost != p.OpenQuantity * p.UnitCost ||
                p.ShippedItemCost != p.ShippedQuantity * p.UnitCost)
                throw Incomplete();
            yield return new(p, r.GetGuid(20), r.GetInt32(21), r.IsDBNull(22) ? null : r.GetString(22));
        }
    }

    internal static Fault Incomplete() => new(409, "opening_valuation_incomplete",
        "Reconcile the admitted opening positions, custody and declared costs before reporting.");

    internal Task WriteBin(ReconciledCsv csv, CancellationToken token)
    {
        var p = Position;
        if (p.BinQuantity == 0) return Task.CompletedTask;
        var visible = ExportCompleteness is not null;
        var basis = p.BinQuantity * p.UnitCost * FinancialMoney.Unit(p.Currency);
        return csv.Detail(p.Currency, [
            null,null,null,null,p.PositionId,null,p.LocationId,p.BinCode,CatalogId,CatalogRevision,
            visible,visible ? "part" : null,visible ? p.ItemNumber : null,null,visible ? p.ColorId : null,
            visible ? "known" : null,visible ? (p.Condition == "N" ? "new" : "used") : null,ExportCompleteness,
            null,null,p.BinQuantity,0,p.BuildQuantity,p.ReservedInBin,0,basis,null,null,"opening-declaration",
            p.BinQuantity,"opening",p.RunId,p.InventoryId], token);
    }
}
