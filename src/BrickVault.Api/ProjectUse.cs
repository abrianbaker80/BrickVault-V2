using System.Data;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record ProjectUseInput([property: JsonRequired] Guid HoldId, [property: JsonRequired] Guid PositionId,
    [property: JsonRequired] Guid LocationId, [property: JsonRequired] string ConfirmedLocationCode,
    [property: JsonRequired] Guid PurchaseId, [property: JsonRequired] int ExpectedRevision, [property: JsonRequired] int Quantity);

internal sealed record ProjectOutput([property: JsonRequired] Guid CatalogId, [property: JsonRequired] int CatalogRevision,
    [property: JsonRequired] Guid LocationId, [property: JsonRequired] string ConfirmedLocationCode,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SetContents? SetContents = null);

internal sealed record ProjectUseCommand([property: JsonRequired] Guid CommandId, [property: JsonRequired] Guid ProjectId,
    [property: JsonRequired] int ProjectRevision, [property: JsonRequired] bool Confirmed, [property: JsonRequired] ProjectUseInput[] Inputs,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectOutput? Output = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] ProjectOpeningUseInput[]? OpeningInputs = null)
{
    public void Validate()
    {
        if (CommandId == Guid.Empty || ProjectId == Guid.Empty || ProjectRevision is < 1 or int.MaxValue ||
            !Confirmed || Inputs is null || OpeningInputs is { Length: 0 } ||
            (Inputs.Length + (OpeningInputs?.Length ?? 0)) is < 1 or > 2000) throw Fault.Invalid();
        if (Output is { } target && (target.CatalogId == Guid.Empty || target.CatalogRevision < 1 ||
            target.LocationId == Guid.Empty || target.ConfirmedLocationCode is not { Length: >= 1 and <= 48 })) throw Fault.Invalid();
        var previous = Guid.Empty;
        foreach (var row in Inputs)
        {
            if (row is null || row.HoldId.CompareTo(previous) <= 0 || row.PositionId == Guid.Empty ||
                row.LocationId == Guid.Empty || row.PurchaseId == Guid.Empty || row.ExpectedRevision < 1 ||
                row.Quantity is < 1 or > 1_000_000 || row.ConfirmedLocationCode is not { Length: >= 1 and <= 48 })
                throw Fault.Invalid();
            previous = row.HoldId;
        }
        if (OpeningInputs is null) return;
        var purchases = Inputs.Select(i => i.HoldId).ToHashSet();
        previous = Guid.Empty;
        foreach (var input in OpeningInputs)
        {
            if (input is null || input.HoldId.CompareTo(previous) <= 0 || purchases.Contains(input.HoldId) ||
                input.ExpectedRevision < 1 || input.RunId == Guid.Empty || input.PositionId == Guid.Empty ||
                input.LocationId == Guid.Empty || input.LocationRevision < 1 || input.Quantity is < 1 or > 1_000_000 ||
                !OpeningPickCommand.Label(input.ConfirmedLocationCode, 48)) throw Fault.Invalid();
            previous = input.HoldId;
        }
    }
}

internal sealed record ProjectUsedMaterial(Guid HoldId, Guid DeliveryId, string PurchaseReference, string DeliveryReference,
    CatalogRow Catalog, string Currency, string? ItemCostMinor, string AdjustmentMinor, bool AdjustmentsComplete,
    string BasisSlots, bool UntrackedMaterials) : IMaterialCost;

internal sealed record ProjectUseEvidence(ProjectUseCommand Command, Receipt Receipt, DateTime RecordedAt,
    IReadOnlyList<ProjectUsedMaterial> Materials,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<ProjectSourceGroup>? Sources = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] CatalogRow? OutputCatalog = null,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] IReadOnlyList<ProjectUsedOpeningMaterial>? OpeningMaterials = null);

internal sealed record ProjectSourceGroup(string Currency, string Reason, IReadOnlyList<ProjectSourcePurchase> Purchases);
internal sealed record ProjectSourcePurchase(Guid PurchaseId, string PurchaseReference, string ItemCostMinor, string AdjustmentMinor);

internal sealed partial class BuildProjects
{
    private const string UseKind = "project-use";
    private static Fault UseConflict() => new(409, "revision_conflict",
        "Review the project, bin labels, catalog revisions, checked-out pieces and purchases before recording use.");

    public async Task<Receipt> RecordUse(ProjectUseCommand command, Guid correlation, CancellationToken token)
    {
        command.Validate();
        var digest = SHA256.HashData(Encoding.UTF8.GetBytes(UseKind + "\n" + JsonSerializer.Serialize(command, Wire.Json)));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, command.CommandId, digest, token) is { } replay) return replay;

        if (command.OpeningInputs is not null) await LockOpeningWriters(connection, tx, token);
        var purchases = command.Inputs.Select(i => i.PurchaseId).Distinct().ToArray();
        var locks = await Rows(connection, tx, """
            SELECT id,revision FROM brickvault.purchases WHERE id=ANY($1) ORDER BY id FOR UPDATE
            """, r => (Id: r.GetGuid(0), Revision: r.GetInt32(1)), token, purchases);
        var revisions = locks.ToDictionary(p => p.Id, p => p.Revision);
        if (command.Inputs.Any(i => revisions.GetValueOrDefault(i.PurchaseId) != i.ExpectedRevision) ||
            command.Inputs.GroupBy(i => i.PurchaseId).Any(g => revisions[g.Key] > int.MaxValue - g.Count())) throw UseConflict();

        await LockProject(connection, tx, command.ProjectId, token);
        var completion = await ConfirmUse(connection, tx, command, token);
        try
        {
            var releases = new Guid[command.Inputs.Length];
            for (var i = 0; i < releases.Length; i++)
            {
                var input = command.Inputs[i];
                var release = new StockHoldReleaseCommand
                {
                    CommandId = Guid.NewGuid(), PurchaseId = input.PurchaseId, HoldId = input.HoldId,
                    ExpectedRevision = revisions[input.PurchaseId]++, Quantity = input.Quantity,
                    Reason = command.Output is null ? "Permanently used in personal build" : "Transferred to finished resale item"
                };
                release.Validate();
                releases[i] = (await BuildHolds.Append(connection, tx, release, release.Digest(), Guid.NewGuid(), token)).EntityId;
            }

            await ConsumeOpening(connection, tx, command, token);

            // A normal completion revision preserves all existing project history and status rules.
            var closed = new Receipt(completion.CommandId, command.ProjectId, command.ProjectRevision + 1, Kind, Guid.NewGuid());
            var childDigest = SHA256.HashData(Encoding.UTF8.GetBytes(Kind + "\n" + JsonSerializer.Serialize(completion, Wire.Json)));
            await AppendRevision(connection, tx, completion, closed, childDigest, token);
            var receipt = new Receipt(command.CommandId, command.ProjectId, closed.Revision, UseKind, correlation);
            await CommandJournal.Append(connection, tx, receipt, digest, null, token);
            await using (var posting = Query(connection, tx, """
                INSERT INTO brickvault.project_consumptions(command_id,project_id,project_revision,completion_id)
                VALUES ($1,$2,$3,$4)
                """, command.CommandId, command.ProjectId, command.ProjectRevision, closed.CommandId))
                await posting.ExecuteNonQueryAsync(token);

            // Several checkouts can come from the same delivery. Each individual insert
            // retires its own slots before the next checkout selects from that delivery.
            for (var i = 0; i < releases.Length; i++)
            {
                var input = command.Inputs[i];
                await using var consume = Query(connection, tx, """
                    INSERT INTO brickvault.project_consumption_inputs
                        (command_id,ordinal,release_id,position_id,delivery_id,location_code,quantity,basis_slots,item_cost_minor)
                    SELECT $1,$2,$3,p.id,d.id,$5,$6,s.slots,
                           brickvault.basis_slot_amount(s.slots,d.quantity,d.item_cost_minor,d.item_cost_extra_digits)
                    FROM brickvault.placement_positions p JOIN brickvault.placements o ON o.id=p.origin_placement_id
                    JOIN brickvault.deliveries d ON d.id=o.delivery_id
                    CROSS JOIN LATERAL (SELECT brickvault.slice_basis_slots(brickvault.open_stock_basis_slots(d.id),0,$6) slots) s
                    WHERE p.id=$4
                    """, command.CommandId, i + 1, releases[i], input.PositionId, input.ConfirmedLocationCode, input.Quantity);
                if (await consume.ExecuteNonQueryAsync(token) != 1) throw UseConflict();
            }
            if (command.Output is { } output)
            {
                await using var create = Query(connection, tx, """
                    INSERT INTO brickvault.project_outputs(command_id,catalog_id,catalog_revision,location_id,location_code,set_contents)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    """, command.CommandId, output.CatalogId, output.CatalogRevision, output.LocationId,
                    output.ConfirmedLocationCode, SetContents.Parameter(output.SetContents));
                await create.ExecuteNonQueryAsync(token);
            }
            await tx.CommitAsync(token);
            return receipt;
        }
        catch (PostgresException ex) when (Transfers.Rejection(ex) is { } rejection) { throw rejection; }
        catch (PostgresException ex) when (ex.ConstraintName is "project_use_invalid" or "project_output_invalid" or "build_project_catalog_stale"
            or "project_holds_outstanding" or "build_project_revision_conflict" or "commands_kind_entity_id_revision_key"
            or "build_project_revisions_pkey" || BuildHolds.Rejection(ex) is not null ||
            ex.ConstraintName?.StartsWith("project_opening_use_", StringComparison.Ordinal) == true)
        {
            throw UseConflict();
        }
    }

    private static async Task<BuildProjectCommand> ConfirmUse(NpgsqlConnection connection, NpgsqlTransaction tx,
        ProjectUseCommand command, CancellationToken token)
    {
        var plans = await Rows(connection, tx, """
            SELECT name,priority,notes,lines FROM brickvault.build_project_revisions
            WHERE project_id=$1 AND revision=$2 AND NOT archived AND build_status='in-progress' AND permanent_use=$3
                AND revision=(SELECT max(revision) FROM brickvault.build_project_revisions WHERE project_id=$1)
            """, r => (Name: r.GetString(0), Priority: r.GetInt32(1), Notes: r.GetString(2),
                Lines: JsonSerializer.Deserialize<SavedLine[]>(r.GetString(3), Wire.Json) ?? throw new InvalidOperationException()),
            token, command.ProjectId, command.ProjectRevision, command.Output is null ? "personal" : "resale");
        if (plans.Count != 1) throw UseConflict();
        var plan = plans.Single();
        if (command.Output is { } output)
        {
            // Pin all reviewed identities in a consistent order through posting.
            var ids = plan.Lines.Select(l => l.Catalog.Id).Append(output.CatalogId).Distinct().ToArray();
            var versions = await Rows(connection, tx, """
                SELECT id,revision,item_type FROM brickvault.catalog
                WHERE id=ANY($1) AND integration_eligible ORDER BY id FOR SHARE
                """, r => (Id: r.GetGuid(0), Revision: r.GetInt32(1), Type: r.GetString(2)), token, ids);
            if (versions.Count != ids.Length || !versions.Any(v => v.Id == output.CatalogId &&
                v.Revision == output.CatalogRevision && (v.Type == "set") == (output.SetContents is not null)))
                throw UseConflict();
        }
        var linked = await LinkedHolds(connection, tx, command.ProjectId, token);
        var required = linked.ToLookup(row => (row.Key.Catalog, row.Key.Revision));
        var opening = await ConfirmOpeningUse(connection, tx, command, token);
        if (required.Select(group => group.Key).Union(opening.Keys).Count() != plan.Lines.Length || plan.Lines.Any(line =>
            required[(line.Catalog.Id, line.Catalog.Revision)].Sum(row => (long)row.Hold.RemainingQuantity) +
            opening.GetValueOrDefault((line.Catalog.Id, line.Catalog.Revision)) != line.Quantity))
            throw UseConflict();

        // Resolve the scanned spelling against the registered bin in the physical
        // write guard. A valid alternative label can differ from the primary code.
        var holds = linked.Select(x => x.Hold).OrderBy(h => h.HoldId).ToArray();
        if (holds.Length != command.Inputs.Length) throw UseConflict();
        foreach (var (hold, input) in holds.Zip(command.Inputs))
            if (!hold.Credited || hold.CheckedOut is not true || hold.HoldId != input.HoldId ||
                hold.PositionId != input.PositionId || hold.LocationId != input.LocationId ||
                hold.PurchaseId != input.PurchaseId || hold.PurchaseRevision != input.ExpectedRevision ||
                hold.RemainingQuantity != input.Quantity) throw UseConflict();
        return new BuildProjectCommand
        {
            CommandId = Guid.NewGuid(), Id = command.ProjectId, ExpectedRevision = command.ProjectRevision,
            Name = plan.Name, Priority = plan.Priority, Notes = plan.Notes, Archived = false,
            Workflow = new("completed", command.Output is null ? "personal" : "resale"),
            Lines = plan.Lines.Select(l => new BuildProjectLineInput(l.Catalog.Id, l.Catalog.Revision, l.Quantity)).ToArray()
        };
    }

    public async Task<ProjectUseEvidence> UseEvidence(Guid projectId, Guid commandId, CancellationToken token, bool includeSources = false)
    {
        if (projectId == Guid.Empty || commandId == Guid.Empty) throw Fault.Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var evidence = await ReadUseEvidence(connection, tx, projectId, commandId, token, includeSources);
        await tx.CommitAsync(token);
        return evidence;
    }

    private static async Task<ProjectUseEvidence> ReadUseEvidence(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid projectId, Guid commandId, CancellationToken token, bool includeSources)
    {
        var postings = await Rows(connection, tx, """
            SELECT u.project_revision,c.revision,c.correlation_id,a.occurred_at,
                o.catalog_id,o.catalog_revision,o.location_id,o.location_code,o.set_contents,o.catalog
            FROM brickvault.project_consumptions u JOIN brickvault.commands c USING(command_id)
            JOIN brickvault.audit a USING(command_id)
            LEFT JOIN brickvault.project_outputs o USING(command_id)
            WHERE project_id=$1 AND u.command_id=$2
            """, r => (Revision: r.GetInt32(0), Receipt: new Receipt(commandId, projectId, r.GetInt32(1), UseKind, r.GetGuid(2)),
                RecordedAt: r.GetDateTime(3), Output: r.IsDBNull(4) ? null : new ProjectOutput(
                    r.GetGuid(4), r.GetInt32(5), r.GetGuid(6), r.GetString(7), SetContents.Read(r, 8)),
                Catalog: r.IsDBNull(9) ? null : FinishedStock.Catalog(r, 9)), token, projectId, commandId);
        if (postings.Count == 0)
            throw new Fault(404, "invalid_reference", "No build receipt was found for this project.");
        var posting = postings.Single();
        var rows = await Rows(connection, tx, """
            WITH RECURSIVE selected AS MATERIALIZED (
                SELECT d.id,d.quantity,d.item_cost_extra_digits,b.currency,precision.known_item_cost_minor,
                    i.quantity AS units,i.basis_slots AS slots,i.ordinal,r.hold_id,i.position_id,h.location_id,
                    i.location_code,r.purchase_id,min(r.expected_purchase_revision) OVER (PARTITION BY r.purchase_id) AS initial_revision,
                    b.reference AS purchase_reference,d.reference AS delivery_reference,
                    (SELECT value->'catalog' FROM jsonb_array_elements(plan.lines)
                        WHERE (value#>>'{catalog,id}')::uuid=p.catalog_id
                          AND (value#>>'{catalog,revision}')::integer=p.catalog_revision) AS catalog
                FROM brickvault.project_consumption_inputs i JOIN brickvault.deliveries d ON d.id=i.delivery_id
                JOIN brickvault.financial_receipt_precision precision ON precision.delivery_id=d.id
                JOIN brickvault.stock_build_hold_releases r ON r.id=i.release_id
                JOIN brickvault.stock_build_holds h ON h.id=r.hold_id
                JOIN brickvault.placement_positions p ON p.id=i.position_id
                JOIN brickvault.purchases b ON b.id=r.purchase_id
                JOIN brickvault.build_project_revisions plan ON plan.project_id=$1 AND plan.revision=$3
                WHERE i.command_id=$2
            )
            """ + MaterialLayerCosts + "\n" + """
            SELECT hold_id,position_id,location_id,location_code,purchase_id,initial_revision,units,id,purchase_reference,
                delivery_reference,catalog,currency,known_cost,allocated,charges_complete,slots::text,untracked,slot_count
            FROM priced ORDER BY ordinal
            """, r =>
            {
                if (r.GetInt64(17) != r.GetInt32(6)) throw new InvalidOperationException("Incomplete project cost slots.");
                return (Input: new ProjectUseInput(r.GetGuid(0), r.GetGuid(1), r.GetGuid(2), r.GetString(3), r.GetGuid(4),
                    r.GetInt32(5), r.GetInt32(6)),
                    Material: new ProjectUsedMaterial(r.GetGuid(0), r.GetGuid(7), r.GetString(8), r.GetString(9),
                        JsonSerializer.Deserialize<CatalogRow>(r.GetString(10), Wire.Json) ?? throw new InvalidOperationException(),
                        r.GetString(11), Optional<decimal>(r, 12)?.ToString("0.###", CultureInfo.InvariantCulture),
                        r.GetDecimal(13).ToString("0", CultureInfo.InvariantCulture), r.GetBoolean(14), r.GetString(15), r.GetBoolean(16)));
            }, token, projectId, commandId, posting.Revision);
        var opening = await UsedOpening(connection, tx, commandId, token);
        if (rows.Count == 0 && opening.Count == 0) throw new InvalidOperationException("Missing build materials.");
        var materials = rows.Select(x => x.Material).ToArray();
        var sources = includeSources && materials.Length > 0 ? await PostedSources(connection, tx, commandId, materials, token) : null;
        return new(new(commandId, projectId, posting.Revision, true, rows.Select(x => x.Input).ToArray(), posting.Output,
                opening.Count == 0 ? null : opening.Select(x => x.Input).ToArray()),
            posting.Receipt, posting.RecordedAt, materials, sources, posting.Catalog,
            opening.Count == 0 ? null : opening.Select(x => x.Material).ToArray());
    }

    private static Task<List<MaterialContribution>> PostedContributions(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid commandId, CancellationToken token)
    {
        // The open slots have changed since checkout. Use the disjoint ranges
        // on this posting, even if other units have since left the same lot.
        return ReadMaterialSources(connection, tx, """
            WITH selected AS MATERIALIZED (
                SELECT delivery_id AS id,range_agg(basis_slots) AS slots,sum(quantity) AS units
                FROM brickvault.project_consumption_inputs WHERE command_id=$1 GROUP BY delivery_id
            )
            """, token, commandId);
    }

    private static async Task<ProjectSourceGroup[]> PostedSources(NpgsqlConnection connection, NpgsqlTransaction tx,
        Guid commandId, ProjectUsedMaterial[] materials, CancellationToken token)
    {
        var contributions = await PostedContributions(connection, tx, commandId, token);
        var byDelivery = contributions.ToLookup(row => row.DeliveryId);
        return materials.GroupBy(row => row.Currency).OrderBy(group => group.Key, StringComparer.Ordinal)
            .Select(group => SourceGroup(group, byDelivery)).ToArray();
    }

    private static ProjectSourceGroup SourceGroup(IGrouping<string, ProjectUsedMaterial> group,
        ILookup<Guid, MaterialContribution> byDelivery)
    {
        var currency = group.Key;
        if (group.Any(m => m.ItemCostMinor is null)) return new(currency, "unknown-cost", []);
        if (group.Any(m => m.UntrackedMaterials)) return new(currency, "unverified-source", []);
        if (group.Any(m => !m.AdjustmentsComplete)) return new(currency, "incomplete-charges", []);
        var sources = group.Select(m => m.DeliveryId).Distinct().SelectMany(id => byDelivery[id]).ToArray();
        var costs = BuildRevenue.Reconcile(currency, group.Select(m => (m.DeliveryId, m.ItemCostMinor, m.AdjustmentMinor)), sources);
        if (costs is null) return new(currency, "unverified-source", []);
        return new(currency, "verified", costs.Select(p => new ProjectSourcePurchase(p.PurchaseId, p.Reference,
            p.ItemMinor.ToString("0.###", CultureInfo.InvariantCulture),
            p.AdjustmentMinor.ToString("0", CultureInfo.InvariantCulture))).ToArray());
    }
}
