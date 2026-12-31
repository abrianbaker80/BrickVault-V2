using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

// The source owns the declared cost. A checked-out hold is a separate physical
// position, never a second cost layer or a countable receipt.
internal sealed record OpeningProjectCustody(Guid RunId, Guid SourceId, OpeningProjectBin Bin, bool MatchesSearch)
{
    internal const string Header = "X-BrickVault-Project-Opening-Custody";

    internal static void Require(HttpContext context)
    {
        if (context.Request.Headers[Header] != "1")
            throw new Fault(426, "project_opening_upgrade_required", "Refresh Workbench to see checked-out opening stock.");
    }

    internal static void Check(HttpContext context, IEnumerable<FinancialOpeningPosition>? rows)
    {
        if (rows?.Any(p => p.ProjectBins is not null || p.ProjectId.HasValue) == true) Require(context);
        if (rows?.Any(p => p.ConsumedQuantity > 0) == true) BuildProjects.RequireOpeningUse(context);
        if (rows?.Any(p => p.IncludesFinishedMaterials) == true) BuildProjects.RequireOpeningFinished(context);
    }

    internal static async Task<ILookup<Guid, OpeningProjectCustody>> Read(NpgsqlConnection connection,
        NpgsqlTransaction tx, string? search, Guid? exact, CancellationToken token)
    {
        // Validate both directions before applying text, paging or bin filters.
        // Only the active project holds are materialized, never the opening roster.
        var rows = await Rows(connection, tx, """
            WITH bins AS (SELECT * FROM brickvault.physical_stock_positions WHERE origin='opening-project')
            SELECT h.run_id,h.position_id,h.hold_id,h.project_id,h.project_location_id,l.code,h.checked_out,
                   (h.hold_id IS NOT NULL AND s.position_id IS NOT NULL AND l.id IS NOT NULL
                    AND h.project_location_id<>s.location_id AND h.checked_out>0
                    AND count(*) OVER (PARTITION BY h.hold_id)=1
                    AND (b.location_id,b.catalog_id,b.catalog_revision,b.quantity)=
                        (h.project_location_id,h.catalog_id,h.catalog_revision,h.checked_out)
                    AND NOT EXISTS (SELECT FROM brickvault.placement_positions p WHERE p.id=h.hold_id)
                    AND NOT EXISTS (SELECT FROM brickvault.opening_stock_scopes o WHERE o.position_id=h.hold_id)) IS TRUE,
                   (coalesce($1::text,'')='' OR h.hold_id=$2::uuid OR h.catalog_id=$2
                     OR strpos(lower(s.item_number),lower($1))>0 OR strpos(lower(c.name),lower($1))>0
                     OR strpos('part',lower($1))>0 OR strpos(lower(l.code),lower($1))>0 OR strpos(s.listing,$1)>0
                     OR l.id=(SELECT location_id FROM brickvault.location_labels
                              WHERE label_key=upper($1 COLLATE "C") COLLATE "default")) IS TRUE
            FROM brickvault.project_opening_custody h FULL JOIN bins b ON b.position_id=h.hold_id
            LEFT JOIN brickvault.opening_stock_scopes s ON (s.run_id,s.position_id,s.location_id,s.listing,s.catalog_id,s.catalog_revision)
                =(h.run_id,h.position_id,h.location_id,h.listing,h.catalog_id,h.catalog_revision)
            LEFT JOIN brickvault.locations l ON l.id=h.project_location_id
            LEFT JOIN brickvault.catalog c ON (c.id,c.revision)=(h.catalog_id,h.catalog_revision)
                AND c.license IN ('operator-owned','permitted')
            ORDER BY h.hold_id
            """, r => !r.GetBoolean(7) ? throw OpeningValuation.Incomplete() :
                new OpeningProjectCustody(r.GetGuid(0), r.GetGuid(1),
                    new(r.GetGuid(2), r.GetGuid(3), r.GetGuid(4), r.GetString(5), r.GetInt32(6)), r.GetBoolean(8)),
            token, Nullable(NpgsqlDbType.Text, search), Nullable(NpgsqlDbType.Uuid, exact));
        return rows.ToLookup(row => row.SourceId);
    }

    internal OpeningValuation InProjectBin(OpeningValuation source)
    {
        var p = source.Position;
        var basis = p.UnitCost * Bin.Quantity;
        return source with
        {
            MatchesSearch = MatchesSearch,
            Position = p with
            {
                ProjectId = Bin.ProjectId, SourcePositionId = p.PositionId, PositionId = Bin.HoldId,
                LocationId = Bin.LocationId, BinCode = Bin.BinCode, ProjectBins = null,
                BinQuantity = Bin.Quantity, OriginalQuantity = Bin.Quantity, OpenQuantity = Bin.Quantity,
                BuildQuantity = Bin.Quantity, ShippedQuantity = 0, CustomerQuantity = 0, UnclaimedQuantity = 0,
                OriginalItemCost = basis, RemainingItemCost = basis, ShippedItemCost = 0, CountShortageOpen = false,
                ConsumedQuantity = 0, ConsumedItemCost = 0, IncludesFinishedMaterials = false
            }
        };
    }
}
