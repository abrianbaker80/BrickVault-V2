using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FinishedBuyer(string OrderId, string InventoryId, int Revision, Guid BindingId, bool Review,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ToteCode,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ParcelLabel)
{
    internal const string Header = "X-BrickVault-Finished-Buyers";
    internal static Fault Upgrade() => new(426, "finished_buyers_upgrade_required",
        "Update Workbench to review reservations for finished builds.");
}

internal sealed record FinishedPosition(Guid PositionId, Guid ProjectId, string ProjectName, Guid LocationId,
    string BinCode, CatalogRow Catalog,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedInspectionStatus? Inspection,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDispositionStatus? Disposition = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedDraftStatus? Draft = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] FinishedBuyer? Buyer = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? ReturnOrderId = null);

internal sealed record FinishedRegisterPage(long MatchingPositions, IReadOnlyList<FinishedPosition> Rows,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] long MatchingLost = 0);

// The output belongs to a build, not to any one supplier. It has its own
// stock identity and remains outside receipt backing and placement allocations.
internal static class FinishedStock
{
    private static Fault Upgrade() => new(426, "finished_stock_upgrade_required",
        "Update Workbench to review finished build inventory.");
    internal static bool Supported(HttpContext context) => context.Request.Headers["X-BrickVault-Finished-Stock"] == "1";

    internal static void Require(HttpContext context)
    {
        if (!Supported(context)) throw Upgrade();
    }

    internal static void Require(HttpContext context, IReadOnlyList<FinishedPosition> rows)
    {
        Require(context);
        if (rows.Any(row => row.ReturnOrderId is not null) && context.Request.Headers["X-BrickVault-Finished-Returns"].ToString() != "1")
            throw new Fault(426, "finished_returns_upgrade_required", "Update Workbench to review returned finished builds.");
        var buyers = FinishedFulfillmentSource.Version(context, FinishedBuyer.Header);
        if ((buyers == 0 && rows.Any(row => row.Buyer is not null)) ||
            (buyers < 2 && rows.Any(row => row.Buyer?.ToteCode is not null)) ||
            (buyers < 3 && rows.Any(row => row.Buyer?.ParcelLabel is not null)))
            throw FinishedBuyer.Upgrade();
        if (rows.Any(row => row.Draft is not null)) FinishedDrafts.Require(context);
        if (rows.Any(row => row.Disposition is not null)) FinishedDispositions.Require(context);
        if (rows.Any(row => row.Inspection is not null)) FinishedInspectionStatus.Require(context);
    }

    // Earlier timeline readers describe every permanent deduction as personal use.
    internal static async Task RequireLegacyHistory(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid id, bool byDelivery, CancellationToken token)
    {
        await using var check = Query(connection, tx, """
            SELECT 1 FROM brickvault.project_consumption_inputs i JOIN brickvault.project_outputs o USING(command_id)
            WHERE
            """ + (byDelivery ? " i.delivery_id=$1" : " i.position_id=$1") + " LIMIT 1", id);
        if (await check.ExecuteScalarAsync(token) is not null) throw Upgrade();
    }

    internal static CatalogRow Catalog(NpgsqlDataReader r, int index) =>
        JsonSerializer.Deserialize<CatalogRow>(r.GetString(index), Wire.Json) ?? throw new InvalidOperationException();

    private const string Columns = """
        SELECT o.command_id,u.project_id,plan.name,o.location_id,l.code,o.catalog,o.set_contents,
               o.inspection_version,o.inspection_stock_revision,o.counted_quantity,o.assessment,o.review_required,o.revision,
               o.disposition_state,o.disposition_revision,o.disposition_id,o.loss_id,
               d.version,d.action,d.offer_id,d.currency,d.unit_price_minor,
               b.order_id::text,b.inventory_id::text,b.revision,b.finished_binding_id,b.state='review' OR o.review_required,t.tote_code,t.parcel_label,ret.order_id::text
        """;
    private const string From = """

        FROM brickvault.onhand_project_outputs o
        JOIN brickvault.project_consumptions u USING(command_id)
        JOIN brickvault.build_project_revisions plan ON plan.command_id=u.completion_id
        JOIN brickvault.locations l ON l.id=o.location_id
        LEFT JOIN brickvault.finished_returns ret ON ret.position_id=o.command_id
        LEFT JOIN brickvault.current_finished_drafts d ON d.position_id=o.command_id AND ret.id IS NULL
        LEFT JOIN brickvault.current_finished_buyers b ON b.position_id=o.command_id
        LEFT JOIN brickvault.finished_totes t ON t.position_id=o.command_id
        """;
    private const string Filtered = From + """

        WHERE ($5::uuid IS NULL OR o.command_id=$5)
          AND ($3::text IS NULL OR o.catalog->>'itemType'=$3)
          AND ($4::uuid IS NULL OR (o.location_id=$4 AND t.pick_id IS NULL))
          AND ($1='' OR o.command_id=$2 OR u.project_id=$2 OR o.catalog_id=$2
            OR EXISTS (SELECT FROM brickvault.finished_draft_events e
                WHERE e.command_id=$2 AND e.action='create' AND e.position_id=o.command_id)
            OR strpos(lower(plan.name),lower($1))>0 OR strpos(lower(t.tote_code),lower($1))>0
            OR strpos(lower(t.parcel_label),lower($1))>0
            OR (t.pick_id IS NULL AND strpos(lower(l.code),lower($1))>0)
            OR strpos(lower(o.catalog->>'itemNumber'),lower($1))>0
            OR strpos(lower(o.catalog->>'name'),lower($1))>0 OR strpos(lower(o.catalog->>'itemType'),lower($1))>0
            OR (t.pick_id IS NULL AND o.location_id=(SELECT location_id FROM brickvault.location_labels
                WHERE label_key=upper($1 COLLATE "C") COLLATE "default")))
        """;

    private static FinishedPosition Position(NpgsqlDataReader r) =>
        new(r.GetGuid(0), r.GetGuid(1), r.GetString(2), r.GetGuid(3), r.GetString(4), Catalog(r, 5), SetContents.Read(r, 6), FinishedInspectionStatus.Read(r, 7),
            FinishedDispositionStatus.Read(r, 13), FinishedDraftStatus.Read(r, 17),
            r.IsDBNull(22) ? null : new FinishedBuyer(r.GetString(22), r.GetString(23), r.GetInt32(24), r.GetGuid(25), r.GetBoolean(26),
                r.IsDBNull(27) ? null : r.GetString(27), r.IsDBNull(28) ? null : r.GetString(28)), r.IsDBNull(29) ? null : r.GetString(29));

    internal static async Task<List<FinishedPosition>?> InBin(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid id, CancellationToken token)
    {
        var rows = await Rows(connection, tx, Columns + From + " WHERE o.location_id=$1 AND t.pick_id IS NULL AND o.disposition_state IS DISTINCT FROM 'lost' ORDER BY o.command_id",
            Position, token, id);
        return rows.Count > 0 ? rows : null;
    }

    internal static async Task<bool> Matches(NpgsqlConnection c, NpgsqlTransaction tx, object[] filters, CancellationToken token)
    {
        await using var check = Query(c, tx, "SELECT 1" + Filtered + " AND t.pick_id IS NULL AND o.disposition_state IS DISTINCT FROM 'lost' LIMIT 1", filters);
        return await check.ExecuteScalarAsync(token) is not null;
    }

    internal static async Task<FinishedRegisterPage?> Read(NpgsqlConnection connection, NpgsqlTransaction tx,
        Func<object[]> filters, Guid? after, int limit, CancellationToken token, bool reviewOnly = false,
        bool exceptionsOnly = false)
    {
        // A lost unit has an inspectable position and cost history but occupies no bin.
        var where = Filtered + (reviewOnly ? " AND o.review_required"
            : exceptionsOnly ? " AND (o.disposition_state IN ('lost','quarantined') OR (ret.id IS NOT NULL AND o.review_required))"
            : " AND ($5::uuid IS NOT NULL OR o.disposition_state IS DISTINCT FROM 'lost')");
        var (count, lost) = (await Rows(connection, tx,
            "SELECT count(*),count(*) FILTER (WHERE o.disposition_state='lost')" + where,
            r => (r.GetInt64(0), r.GetInt64(1)), token, filters())).Single();
        if (count == 0) return null;
        var rows = await Rows(connection, tx, Columns + where +
            " AND ($6::uuid IS NULL OR o.command_id>$6) ORDER BY o.command_id LIMIT $7",
            Position, token, [.. filters(), Nullable(NpgsqlDbType.Uuid, after), limit + 1]);
        return new(count, rows, lost);
    }
}
