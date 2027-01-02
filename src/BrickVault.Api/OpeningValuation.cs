using System.Runtime.CompilerServices;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// Profitability, bin details, the register and the position CSV use the same
// reconciliation. Only the register applies a search to the validated scope.
internal sealed record OpeningValuation(FinancialOpeningPosition Position, Guid CatalogId, int CatalogRevision,
    string? ExportCompleteness, bool MatchesSearch)
{
    internal static async IAsyncEnumerable<OpeningValuation> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        [EnumeratorCancellation] CancellationToken token, Guid? locationId = null, Guid? positionId = null,
        string? registerSearch = null, Guid? catalogId = null, int? catalogRevision = null, bool storage = false)
    {
        object[] Scope() => [Nullable(NpgsqlDbType.Uuid, locationId), Nullable(NpgsqlDbType.Uuid, positionId)];
        // Check the frozen roster independently of the valuation and custody
        // controls. Even an emptied position with no physical row must match.
        // Text and pagination must never filter away a reconciliation failure.
        // Empty positions are visible only for an exact ID. Match the same
        // four UUID spellings as Workbench, excluding .NET's hex initializer.
        Guid? exact = registerSearch is not null && Guid.TryParse(registerSearch, out var id) &&
            (registerSearch.Equals(id.ToString("D"), StringComparison.OrdinalIgnoreCase) ||
             registerSearch.Equals(id.ToString("N"), StringComparison.OrdinalIgnoreCase) ||
             registerSearch.Equals(id.ToString("B"), StringComparison.OrdinalIgnoreCase) ||
             registerSearch.Equals(id.ToString("P"), StringComparison.OrdinalIgnoreCase)) ? id : null;
        var custody = await OpeningProjectCustody.Read(connection, tx, registerSearch, exact, token);
        bool InScope(Guid bin, Guid position) => (!locationId.HasValue || locationId == bin) &&
            (!positionId.HasValue || positionId == position);
        // When a project bin or hold ID was requested, reconcile its original
        // position as well, but only emit the requested physical rows.
        var sources = storage && (locationId.HasValue || positionId.HasValue)
            ? custody.Where(group => group.Any(h => InScope(h.Bin.LocationId, h.Bin.HoldId))).Select(g => g.Key).ToArray()
            : Array.Empty<Guid>();
        if (registerSearch is null && sources.Length == 0)
        {
            await using var present = Query(connection, tx, """
                SELECT 1 FROM brickvault.opening_stock_scopes
                WHERE ($1::uuid IS NULL OR location_id=$1) AND ($2::uuid IS NULL OR position_id=$2) LIMIT 1
                """, Scope());
            if (await present.ExecuteScalarAsync(token) is null) yield break;
        }
        await using var command = Query(connection, tx, """
            WITH roster AS MATERIALIZED (SELECT * FROM brickvault.opening_stock_scopes
                WHERE ($1::uuid IS NULL OR location_id=$1) AND ($2::uuid IS NULL OR position_id=$2) OR position_id=ANY($7::uuid[])),
            scope AS MATERIALIZED (SELECT * FROM brickvault.financial_opening_controls
                WHERE ($1::uuid IS NULL OR location_id=$1) AND ($2::uuid IS NULL OR position_id=$2) OR position_id=ANY($7::uuid[])),
            stock AS MATERIALIZED (SELECT * FROM brickvault.financial_opening_inventory
                WHERE ($1::uuid IS NULL OR location_id=$1) AND ($2::uuid IS NULL OR position_id=$2) OR position_id=ANY($7::uuid[])),
            bins AS MATERIALIZED (SELECT * FROM brickvault.physical_stock_positions
                WHERE origin='opening' AND ((($1::uuid IS NULL OR location_id=$1) AND ($2::uuid IS NULL OR position_id=$2))
                    OR position_id=ANY($7)))
            SELECT v.run_id,v.position_id,v.location_id,v.code,v.listing,v.item_number,v.color_id,v.condition_code,
                   v.currency,v.quantity,v.on_hand,v.shipped,v.build_units,v.customer_units,v.unclaimed_units,
                   v.unit_cost,v.recorded_cost,v.on_hand_cost,v.shipped_cost,coalesce(b.quantity,0),
                   s.catalog_id,s.catalog_revision,c.completeness,
                   a.position_id IS NOT NULL AND s.position_id IS NOT NULL AND v.position_id IS NOT NULL AND
                   count(*) OVER (PARTITION BY s.position_id)=1 AND
                   (a.location_id,a.catalog_id,a.catalog_revision,a.listing,a.quantity,a.item_number,a.color_id,a.condition_code,l.code)=
                       (s.location_id,s.catalog_id,s.catalog_revision,s.listing,s.quantity,s.item_number,s.color_id,s.condition_code,v.code) AND
                   (($3::text IS NULL AND $5::uuid IS NULL) OR NOT EXISTS (SELECT FROM brickvault.placement_positions p WHERE p.id=s.position_id)) AND
                   (s.currency,s.unit_cost,s.recorded_cost,s.build_units,s.unclaimed_units,s.shipped)=
                       (v.currency,v.unit_cost,v.recorded_cost,v.build_units,v.unclaimed_units,v.shipped) AND
                   s.shipped_minor=v.shipped_cost*100 AND s.customer_units-s.shipped=v.customer_units AND
                   (s.consumed_units,s.consumed_cost)=(v.consumed_units,v.consumed_cost) AND
                   v.on_hand-s.in_custody-s.project_checked_out=coalesce(b.quantity,0) AND
                   (b.position_id IS NULL OR (b.location_id,b.catalog_id,b.catalog_revision)=
                       (s.location_id,s.catalog_id,s.catalog_revision)) AS matched,
                   ($3 IS NULL OR ((b.quantity>0 OR s.position_id=$2 OR s.position_id=$4::uuid)
                       AND ($3='' OR s.position_id=$4 OR s.catalog_id=$4
                            OR strpos(lower(s.item_number),lower($3))>0 OR strpos(lower(c.name),lower($3))>0
                            OR strpos('part',lower($3))>0 OR strpos(lower(l.code),lower($3))>0
                            OR strpos(s.listing,$3)>0 OR l.id=(
                                SELECT location_id FROM brickvault.location_labels
                                WHERE label_key=upper($3 COLLATE "C") COLLATE "default")))) IS TRUE AS matches_search,
                   shortage.open_shortage_id IS NOT NULL AS count_shortage_open,s.project_checked_out::integer,
                   v.consumed_units::integer,v.consumed_cost,
                   EXISTS (SELECT FROM brickvault.project_opening_consumption_inputs i
                           WHERE i.run_id=v.run_id AND i.position_id=v.position_id AND i.output_location_id IS NOT NULL)
            FROM scope s FULL JOIN stock v
                USING (run_id,position_id,location_id,listing,quantity,item_number,color_id,condition_code)
            FULL JOIN bins b ON b.position_id=s.position_id
            FULL JOIN roster a ON a.run_id=s.run_id AND a.position_id=s.position_id
            LEFT JOIN brickvault.opening_count_shortages shortage
                ON (shortage.run_id,shortage.position_id)=(s.run_id,s.position_id)
            LEFT JOIN brickvault.locations l ON l.id=a.location_id
            LEFT JOIN brickvault.catalog c ON c.id=s.catalog_id AND c.revision=s.catalog_revision
                AND c.license IN ('operator-owned','permitted')
            -- Keep every projection of a selected position. A conflicting valuation
            -- can lose all catalog columns in the full join and must still fail.
            WHERE $5::uuid IS NULL OR coalesce(a.position_id,s.position_id,b.position_id,v.position_id) IN (
                SELECT position_id FROM roster WHERE (catalog_id,catalog_revision)=($5,$6::integer)
                UNION ALL SELECT position_id FROM scope WHERE (catalog_id,catalog_revision)=($5,$6)
                UNION ALL SELECT position_id FROM bins WHERE (catalog_id,catalog_revision)=($5,$6)
            )
            ORDER BY CASE WHEN $3 IS NOT NULL OR $5 IS NOT NULL THEN v.position_id END,v.code,v.item_number,v.listing,v.position_id
            """, [.. Scope(), Nullable(NpgsqlDbType.Text, registerSearch), Nullable(NpgsqlDbType.Uuid, exact),
                Nullable(NpgsqlDbType.Uuid, catalogId), Nullable(NpgsqlDbType.Integer, catalogRevision), sources]);
        await using var r = await command.ExecuteReaderAsync(token);
        while (await r.ReadAsync(token))
        {
            if (r.IsDBNull(23) || !r.GetBoolean(23)) throw Incomplete();
            var p = new FinancialOpeningPosition(r.GetGuid(0),r.GetGuid(1),r.GetGuid(2),r.GetString(3),
                r.GetString(4),r.GetString(5),r.GetInt32(6),r.GetString(7),r.GetString(8),r.GetInt32(9),
                r.GetInt32(10),r.GetInt32(11),r.GetInt32(12),r.GetInt32(13),r.GetInt32(14),r.GetDecimal(15),
                r.GetDecimal(16),r.GetDecimal(17),r.GetDecimal(18),r.GetInt32(19),r.GetBoolean(25),
                ConsumedQuantity: r.GetInt32(27), ConsumedItemCost: r.GetDecimal(28))
                { IncludesFinishedMaterials = r.GetBoolean(29) };
            var moves = custody[p.PositionId];
            if (custody.Contains(p.PositionId))
            {
                if (moves.Any(m => m.RunId != p.RunId)) throw Incomplete();
                p = p with { ProjectBins = moves.Select(m => m.Bin).ToArray() };
            }
            if (p.CheckedOut != r.GetInt32(26) || p.CheckedOut > p.BuildQuantity ||
                p.OriginalQuantity <= 0 || p.BinQuantity < 0 || p.ShippedQuantity < 0 || p.BuildQuantity < 0 ||
                p.CustomerQuantity < 0 || p.UnclaimedQuantity < 0 || p.UnitCost < 0 ||
                (long)p.BinQuantity + p.CheckedOut > p.OpenQuantity || p.ReservedInBin < 0 ||
                p.ConsumedQuantity < 0 || p.ConsumedItemCost != p.ConsumedQuantity * p.UnitCost ||
                p.OriginalQuantity != (long)p.OpenQuantity + p.ShippedQuantity + p.ConsumedQuantity ||
                p.OpenQuantity != (long)p.BuildQuantity + p.CustomerQuantity + p.UnclaimedQuantity ||
                p.OriginalItemCost != p.OriginalQuantity * p.UnitCost ||
                p.RemainingItemCost != p.OpenQuantity * p.UnitCost ||
                p.ShippedItemCost != p.ShippedQuantity * p.UnitCost)
                throw Incomplete();
            var source = new OpeningValuation(p, r.GetGuid(20), r.GetInt32(21), r.IsDBNull(22) ? null : r.GetString(22), r.GetBoolean(24));
            if (InScope(p.LocationId, p.PositionId)) yield return source;
            if (storage)
                foreach (var move in moves)
                    if (InScope(move.Bin.LocationId, move.Bin.HoldId)) yield return move.InProjectBin(source);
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
            null,null,p.BinQuantity,0,p.BuildQuantity-p.CheckedOut,p.ReservedInBin,0,basis,null,null,"opening-declaration",
            p.BinQuantity,p.ProjectId.HasValue ? "opening-project" : "opening",p.RunId,p.InventoryId,null,null,null,null,null,null,null,null,null,null,0,null], token);
    }
}
