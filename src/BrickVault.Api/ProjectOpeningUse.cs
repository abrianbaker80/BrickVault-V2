using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectOpeningUseInput(
    [property: JsonRequired] Guid HoldId, [property: JsonRequired] int ExpectedRevision,
    [property: JsonRequired] Guid RunId, [property: JsonRequired] Guid PositionId,
    [property: JsonRequired] Guid LocationId, [property: JsonRequired] int LocationRevision,
    [property: JsonRequired] string ConfirmedLocationCode, [property: JsonRequired] int Quantity);

internal sealed record ProjectUsedOpeningMaterial(Guid HoldId, string InventoryId, CatalogRow Catalog,
    string Currency, string ItemCostMinor);

internal sealed partial class BuildProjects
{
    internal const string OpeningUseHeader = "X-BrickVault-Project-Opening-Use";

    internal const string OpeningFinishedHeader = "X-BrickVault-Project-Opening-Finished";

    internal static void RequireOpeningFinished(HttpContext context)
    {
        if (context.Request.Headers[OpeningFinishedHeader] != "1")
            throw new Fault(426, "project_opening_upgrade_required", "Refresh Workbench to review opening pieces transferred to resale stock.");
    }

    internal static void RequireOpeningUse(HttpContext context)
    {
        if (context.Request.Headers[OpeningUseHeader] != "1")
            throw new Fault(426, "project_opening_upgrade_required", "Refresh Workbench to review opening pieces used in builds.");
    }

    private static async Task LockOpeningWriters(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token)
    {
        // Serialize with admission, order scans, order reads, customer claims and inventory sweeps.
        // The database repeats these guards and re-evaluates the proof at insertion time.
        foreach (var sql in new[] { "SELECT pg_advisory_xact_lock_shared(471139,145)",
            "SELECT pg_advisory_xact_lock(471139,64)", "SELECT pg_advisory_xact_lock(471139,65)",
            "SELECT pg_advisory_xact_lock(471139,66)", "SELECT pg_advisory_xact_lock(471139,63)" })
        {
            await using var guard = Query(connection, tx, sql);
            await guard.ExecuteNonQueryAsync(token);
        }
    }

    private static async Task<Dictionary<(Guid, int), long>> ConfirmOpeningUse(NpgsqlConnection connection,
        NpgsqlTransaction tx, ProjectUseCommand command, CancellationToken token)
    {
        var inputs = command.OpeningInputs ?? [];
        var active = await Rows(connection, tx, """
            SELECT h.hold_id,h.revision,h.run_id,h.position_id,h.project_location_id,l.revision,
                   h.remaining_quantity,h.checked_out,h.catalog_id,h.catalog_revision,h.credited
            FROM brickvault.current_project_opening_reservations h
            LEFT JOIN brickvault.locations l ON l.id=h.project_location_id
            WHERE h.project_id=$1 ORDER BY h.hold_id
            """, r => (Hold: r.GetGuid(0), Revision: r.GetInt32(1), Run: r.GetGuid(2), Position: r.GetGuid(3),
                Location: Optional<Guid>(r,4), LocationRevision: Optional<int>(r,5),
                Remaining: r.GetInt32(6), CheckedOut: r.GetInt32(7), Key: (r.GetGuid(8), r.GetInt32(9)),
                Credited: r.GetBoolean(10)), token, command.ProjectId);
        if (active.Count != inputs.Length) throw UseConflict();
        Dictionary<(Guid, int), long> totals = [];
        foreach (var (hold, input) in active.Zip(inputs))
        {
            if (!hold.Credited || hold.Hold != input.HoldId || hold.Revision != input.ExpectedRevision ||
                hold.Run != input.RunId || hold.Position != input.PositionId || hold.Location != input.LocationId ||
                hold.LocationRevision != input.LocationRevision || hold.CheckedOut != input.Quantity ||
                hold.Remaining != input.Quantity) throw UseConflict();
            totals[hold.Key] = totals.GetValueOrDefault(hold.Key) + input.Quantity;
        }
        return totals;
    }

    private static async Task ConsumeOpening(NpgsqlConnection connection, NpgsqlTransaction tx,
        ProjectUseCommand command, CancellationToken token)
    {
        if (command.OpeningInputs is not { } inputs) return;
        // The insert binds the original lot and its declared basis and closes
        // that checkout. The deferred checks require this same completion.
        for (var index = 0; index < inputs.Length; index++)
        {
            var item = inputs[index];
            await using var insert = Query(connection, tx, """
                INSERT INTO brickvault.project_opening_consumption_inputs(command_id,ordinal,project_id,
                    project_revision,hold_id,expected_revision,run_id,position_id,location_id,location_revision,
                    location_code,quantity,output_location_id)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
                """, command.CommandId, index + 1, command.ProjectId, command.ProjectRevision, item.HoldId,
                item.ExpectedRevision, item.RunId, item.PositionId, item.LocationId, item.LocationRevision,
                item.ConfirmedLocationCode, item.Quantity, Nullable(NpgsqlTypes.NpgsqlDbType.Uuid, command.Output?.LocationId));
            if (await insert.ExecuteNonQueryAsync(token) != 1) throw UseConflict();
        }
    }

    private static async Task<List<(ProjectOpeningUseInput Input, ProjectUsedOpeningMaterial Material)>> UsedOpening(
        NpgsqlConnection connection, NpgsqlTransaction tx, Guid commandId, CancellationToken token) =>
        await Rows(connection, tx, """
            SELECT hold_id,expected_revision,run_id,position_id,location_id,location_revision,location_code,
                   quantity,listing,catalog,currency,unit_cost,item_cost
            FROM brickvault.project_opening_consumption_inputs WHERE command_id=$1 ORDER BY ordinal
            """, r =>
            {
                var input = new ProjectOpeningUseInput(r.GetGuid(0),r.GetInt32(1),r.GetGuid(2),r.GetGuid(3),
                    r.GetGuid(4),r.GetInt32(5),r.GetString(6),r.GetInt32(7));
                var catalog = JsonSerializer.Deserialize<CatalogRow>(r.GetString(9), Wire.Json) ?? throw OpeningValuation.Incomplete();
                var cost = r.GetDecimal(12);
                if (r.GetDecimal(11) * input.Quantity != cost) throw OpeningValuation.Incomplete();
                return (input, new ProjectUsedOpeningMaterial(input.HoldId, r.GetString(8), catalog, r.GetString(10),
                    (cost * FinancialMoney.Unit(r.GetString(10))).ToString("0.###", CultureInfo.InvariantCulture)));
            }, token, commandId);
}
