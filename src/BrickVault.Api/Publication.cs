using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication(NpgsqlDataSource db)
{
    private sealed record Intent(Guid Id, PublicationIntentCommand Command, PublicationBasis Basis, PublicationListing? Desired,
        PublicationListing? Observed, PublicationListing? Before, string[] Affected, Guid? AttemptId, PublicationOutcome? Outcome,
        string State, string Reason, int Revision, bool Fenced, bool RefreshRequested, DateTime CreatedAt, DateTime UpdatedAt);

    private const string Source = "bricklink-simulator";
    private const string Columns = """
        id, command, basis, desired, observed, before_image, affected, attempt_id, outcome, state, reason, revision,
        fenced, refresh_requested, created_at, updated_at
        """;

    internal async Task<PublicationPage> Page(Guid? offerId, Guid? before, int limit, CancellationToken token)
    {
        if (offerId == Guid.Empty || before == Guid.Empty || limit is < 1 or > 100)
            throw new Fault(400, "invalid_publication_page", "Choose a valid offer, cursor and page size.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var offer = Nullable(NpgsqlDbType.Uuid, offerId);
        DateTime? cursor = null;
        if (before is Guid id)
        {
            await using var lookup = Query(connection, tx, """
                SELECT created_at FROM brickvault.sim_publication_intents WHERE id=$1 AND ($2::uuid IS NULL OR offer_id=$2)
                """, id, offer);
            cursor = await lookup.ExecuteScalarAsync(token) as DateTime? ??
                throw new Fault(404, "unknown_publication_cursor", "The cursor does not identify a request in this journal.");
        }
        var intents = await Load(connection, tx, """
            WHERE ($1::uuid IS NULL OR offer_id=$1)
              AND ($2::timestamptz IS NULL OR created_at<$2 OR (created_at=$2 AND id>$3))
            ORDER BY created_at DESC,id LIMIT $4
            """, token, Nullable(NpgsqlDbType.Uuid, offerId), Nullable(NpgsqlDbType.TimestampTz, cursor),
            Nullable(NpgsqlDbType.Uuid, before), limit + 1);
        var nextBefore = intents.Count > limit ? intents[limit - 1].Id : (Guid?)null;
        var rows = new List<PublicationRow>();
        foreach (var intent in intents.Take(limit)) rows.Add(await Present(connection, tx, intent, token));
        var fence = (await Rows(connection, tx, "SELECT id,offer_id,state FROM brickvault.sim_publication_intents WHERE fenced",
            row => new PublicationJournalFence(row.GetGuid(0), row.GetGuid(1), row.GetString(2)), token)).SingleOrDefault();
        var reading = (await Rows(connection, tx, """
            SELECT evidence,observed_at FROM brickvault.sim_publication_reads WHERE complete ORDER BY observed_at DESC,id LIMIT 1
            """, row => (Listings: Read<PublicationListing[]>(row, 0)!, At: (DateTime?)row.GetDateTime(1)), token)).SingleOrDefault();
        var active = await Rows(connection, tx, "SELECT inventory_id::text FROM brickvault.sim_listing_ownership WHERE retired_at IS NULL",
            row => row.GetString(0), token);
        await tx.CommitAsync(token);
        var known = active.ToHashSet();
        return new(Source, rows, fence, nextBefore, reading.Listings?.Where(lot => !known.Contains(lot.InventoryId!)).ToArray() ?? [], reading.At);
    }

    internal async Task<PublicationRow> Get(Guid id, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        return await Present(connection, tx, await One(connection, tx, id, token), token);
    }

    internal async Task<PublicationRow> CommandReceipt(Guid commandId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var intent = (await Rows(connection, tx, "SELECT intent_id FROM brickvault.sim_publication_events WHERE command_id=$1",
            row => row.GetGuid(0), token, commandId)).SingleOrDefault();
        if (intent == Guid.Empty)
            throw new Fault(404, "unknown_publication_command", "The selected publication command has no recorded receipt.");
        return await Present(connection, tx, await One(connection, tx, intent, token), token);
    }

    internal async Task<PublicationPreview> Preview(Guid offerId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var current = await Basis(connection, tx, offerId, token);
        var ids = await Rows(connection, tx, """
            SELECT id FROM brickvault.sim_publication_intents
            WHERE offer_id=$1 AND (fenced OR state IN ('queued','blocked')) ORDER BY created_at DESC,id
            """, row => row.GetGuid(0), token, offerId);
        var observed = (await Rows(connection, tx, """
            SELECT observed FROM brickvault.sim_publication_intents WHERE offer_id=$1 AND observed IS NOT NULL
            ORDER BY created_at DESC,id LIMIT 1
            """, row => Read<PublicationListing>(row, 0), token, offerId)).SingleOrDefault();
        var desired = (await Rows(connection, tx, """
            SELECT desired FROM brickvault.sim_publication_intents WHERE offer_id=$1 AND state IN ('queued','confirmed')
            ORDER BY created_at DESC,id LIMIT 1
            """, row => Read<PublicationListing>(row, 0), token, offerId)).SingleOrDefault();
        var reasons = new List<string>();
        if (!current.Offer.Eligible) reasons.Add("local_offer_unverified");
        if (current.BindingId.HasValue && current.Baseline is null) reasons.Add("bound_inventory_unobserved");
        if ((await Load(connection, tx, "WHERE fenced LIMIT 1", token)).Count != 0) reasons.Add("uncertain_write_fenced");
        return new(offerId, await AuthorizationToken(connection, tx, current, token), current.Offer, current.BindingId,
            observed ?? current.Baseline, desired ?? current.Baseline,
            ids, reasons, Operations(current));
    }

    internal async Task<PublicationRow> Save(PublicationIntentCommand command, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.OfferId == Guid.Empty || !PublicationRules.ValidReason(command.Reason) ||
            !PublicationRules.ValidTerms(command.Terms) || command.Operation is not ("create" or "quantity" or "terms" or "withdraw" or "retain" or "delete"))
            throw new Fault(400, "invalid_publication", "Select a supported, scoped simulator intent and reason.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var digest = PublicationRules.Digest(command);
        if (await Replay(connection, tx, command.CommandId, digest, token) is { } existing) return existing;
        var basis = await Basis(connection, tx, command.OfferId, token);
        if (command.Token != await AuthorizationToken(connection, tx, basis, token)) throw Stale();
        if (command.Terms?.UnitPriceMinor is not null &&
            await Pricing.PriceDispatchProblem(connection, tx, basis.BindingId, null, token) is not null)
            throw new Fault(409, "price_locked", "Unlock the lot with a recorded reason before changing its price.");
        var desired = ChangedTarget(command, basis);
        var pending = await Load(connection, tx, "WHERE offer_id=$1 AND state='queued'", token, command.OfferId);
        foreach (var prior in pending)
            await Change(connection, tx, prior with { State = "superseded", Reason = "superseded_by_new_intent" }, token);
        var saved = await Queue(connection, tx, command, basis, desired, digest, token);
        var response = await Present(connection, tx, saved, token);
        await tx.CommitAsync(token);
        return response;
    }

    internal static async Task QueuePricing(NpgsqlConnection connection, NpgsqlTransaction tx, PublicationIntentCommand command,
        PublicationBasis basis, CancellationToken token)
    {
        var desired = ChangedTarget(command, basis);
        await RequireOpenIssuer(connection, tx, command.CommandId, token);
        await Queue(connection, tx, command, basis, desired, PublicationRules.Digest(command), token);
    }

    private static PublicationListing? ChangedTarget(PublicationIntentCommand command, PublicationBasis basis)
    {
        var desired = PublicationRules.Target(command, basis, basis.Baseline);
        if (desired is not null && PublicationRules.Same(desired, basis.Baseline))
            throw PublicationRules.Invalid("The authorized intent does not change the observed listing.");
        return desired;
    }

    private static async Task<Intent> Queue(NpgsqlConnection connection, NpgsqlTransaction tx, PublicationIntentCommand command,
        PublicationBasis basis, PublicationListing? desired, string digest, CancellationToken token)
    {
        await Exec(connection, tx, """
            INSERT INTO brickvault.sim_publication_intents(id,offer_id,binding_id,command,basis,desired,reason)
            VALUES($1,$2,$3,$4,$5,$6,'operator_authorized')
            """, token, command.CommandId, command.OfferId, Nullable(NpgsqlDbType.Uuid, basis.BindingId), Json(command), Json(basis), Json(desired));
        var saved = await One(connection, tx, command.CommandId, token);
        await AppendEvent(connection, tx, saved, token, command.CommandId, digest, command.Reason);
        return saved;
    }

    internal async Task<PublicationRow> Resolve(Guid id, PublicationResolutionCommand command, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || !PublicationRules.ValidReason(command.Reason) ||
            command.Resolution is not ("acknowledge" or "cancel" or "refresh" or "inspect-settlement" or "close-settlement"))
            throw new Fault(400, "invalid_publication_resolution", "Select a scoped review action and record its reason.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await LockLocal(connection, tx, token);
        var digest = PublicationRules.Digest(new { id, command });
        if (await Replay(connection, tx, command.CommandId, digest, token) is { } prior) return prior;
        var current = await One(connection, tx, id, token);
        if (command.ReviewToken != await ReviewToken(connection, tx, current, token)) throw Stale();
        var updated = command.Resolution switch
        {
            "cancel" when !current.Fenced && current.State is "queued" or "blocked" or "rejected" =>
                current with { State = "cancelled", Reason = "operator_cancelled" },
            "refresh" when current.State is "blocked" or "uncertain" or "observed-converged" =>
                current with { RefreshRequested = true, Reason = "operator_requested_fresh_read" },
            "inspect-settlement" when current.Fenced && !current.RefreshRequested && current.State is "uncertain" or "observed-converged" =>
                current with { Reason = "inspect_settlement", RefreshRequested = true },
            "close-settlement" when SettlementReady(current) => current with { Reason = "close_settlement", RefreshRequested = true },
            "acknowledge" when CanAcceptObservation(current) =>
                current with { State = "cancelled", Reason = "accepted_remote_observation" },
            "acknowledge" when current.Fenced && current.State is "uncertain" or "observed-converged" =>
                current with { Reason = "operator_acknowledged_uncertainty" },
            _ => throw PublicationRules.Invalid("This review action is unavailable for the current publication state."),
        };
        var saved = await Change(connection, tx, updated, token, command.CommandId, digest, command.Reason);
        var result = await Present(connection, tx, saved, token);
        await tx.CommitAsync(token);
        return result;
    }

    internal static async Task<PublicationBasis> Basis(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offerId, CancellationToken token)
    {
        var offer = await LotOwnership.ForPublication(connection, tx, offerId, token) ??
            throw new Fault(404, "unknown_publication_offer", "The selected offer does not exist.");
        var selected = (await Rows(connection, tx, """
            SELECT b.id,l.inventory_id::text,l.scope,l.item_number,l.item_type,l.condition,l.completeness,l.color_id,
                l.quantity,l.description,l.stock_room_id,l.unit_price
            FROM brickvault.current_sim_lot_bindings c JOIN brickvault.sim_lot_bindings b ON b.id=c.id
            JOIN brickvault.sim_inventory_lots l ON l.sweep_id=b.sweep_id AND l.inventory_id=b.inventory_id WHERE b.offer_id=$1
            """, row => (Id: row.GetGuid(0), Lot: ObservedInventoryLot.Read(row, 1)), token, offerId)).SingleOrDefault();
        if (selected.Lot is null) return new(offer, null, null);
        var prior = (await Load(connection, tx, """
            WHERE offer_id=$1 AND observed->>'inventoryId'=$2 AND (state='confirmed' OR reason='accepted_remote_observation')
              AND (binding_id=$3 OR attempt_id=(SELECT command_id FROM brickvault.sim_lot_bindings WHERE id=$3))
            ORDER BY updated_at DESC,id LIMIT 1
            """, token, offerId, selected.Lot.InventoryId, selected.Id)).SingleOrDefault()?.Observed;
        var lot = selected.Lot;
        var price = decimal.TryParse(lot.UnitPrice, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var value) &&
                    value >= 0 && value <= int.MaxValue / 100m && value * 100 == decimal.Truncate(value * 100) ? (int?)(value * 100) : null;
        return new(offer, selected.Id, prior ?? new(lot.InventoryId, lot.ItemNumber, lot.ItemType, lot.Condition,
            lot.Completeness, lot.ColorId, offer.SetContents, lot.Quantity, new(lot.Description, null, price, null, null, lot.StockRoomId, null), lot.Scope));
    }

    private static async Task<PublicationRow> Present(NpgsqlConnection connection, NpgsqlTransaction tx, Intent row, CancellationToken token) =>
        new(row.Id, row.Command.OfferId, row.Command.Operation, row.State, row.Reason, await ReviewToken(connection, tx, row, token),
            row.Before ?? row.Basis.Baseline, row.Desired, row.Observed, row.AttemptId, row.Outcome, row.Affected, row.CreatedAt, row.UpdatedAt,
            row.Fenced, await Rows(connection, tx, """
                SELECT revision,state,reason,recorded_at,command_id,attempt_id,outcome,operator_reason FROM brickvault.sim_publication_events
                WHERE intent_id=$1 ORDER BY revision
                """, r => new PublicationEvent(r.GetInt32(0), r.GetString(1), r.GetString(2), r.GetDateTime(3), Optional<Guid>(r, 4),
                    Optional<Guid>(r, 5), Read<PublicationOutcome>(r, 6), r.IsDBNull(7) ? null : r.GetString(7)), token, row.Id),
            row.Command.Reason, Resolutions(row));

    private static string[] Operations(PublicationBasis basis)
    {
        if (!basis.Offer.Eligible) return [];
        if (basis.BindingId is null) return basis.Offer.BackedQuantity > 0 ? ["create"] : [];
        if (basis.Baseline is not { } known) return [];
        var operations = new List<string> { "terms", "retain" };
        if (known.Quantity > 0 || basis.Offer.BackedQuantity > 0) operations.Add("quantity");
        if (known.Quantity > 0) operations.Add("withdraw");
        if (known is { Quantity: 0, Terms: { Retain: true, StockRoomId: "A" } }) operations.Add("delete");
        return operations.ToArray();
    }

    private static string[] Resolutions(Intent row) => row.State switch
    {
        "queued" or "rejected" => ["cancel"],
        "blocked" when CanAcceptObservation(row) => ["refresh", "acknowledge", "cancel"],
        "blocked" => ["refresh", "cancel"],
        "uncertain" or "observed-converged" when SettlementReady(row) => ["refresh", "acknowledge", "close-settlement"],
        "uncertain" or "observed-converged" when row.Fenced && !row.RefreshRequested => ["refresh", "acknowledge", "inspect-settlement"],
        "uncertain" or "observed-converged" when row.Fenced => ["refresh", "acknowledge"],
        _ => [],
    };

    private static bool CanAcceptObservation(Intent row) => row.State == "blocked" && row.Reason == "review_observation_recorded" &&
        DateTime.UtcNow - row.UpdatedAt <= TimeSpan.FromMinutes(5) && row.Observed is { } current &&
        row.Basis.Baseline is { } baseline && current.InventoryId == baseline.InventoryId &&
        PublicationRules.SameGroup(current, baseline) && current.SetContents == row.Basis.Offer.SetContents;

    private static async Task<string> ReviewToken(NpgsqlConnection connection, NpgsqlTransaction tx, Intent row, CancellationToken token) =>
        PublicationRules.Digest(new { RestoreGeneration, row.Id, row.Revision, Basis = await Basis(connection, tx, row.Command.OfferId, token) });

    internal static async Task<string> AuthorizationToken(NpgsqlConnection connection, NpgsqlTransaction tx, PublicationBasis basis,
        CancellationToken token)
    {
        var open = await Rows(connection, tx, """
            SELECT id,revision,state FROM brickvault.sim_publication_intents
            WHERE offer_id=$1 AND (fenced OR state IN ('queued','blocked')) ORDER BY id
            """, row => new { Id = row.GetGuid(0), Revision = row.GetInt32(1), State = row.GetString(2) }, token, basis.Offer.Id);
        return PublicationRules.Digest(new { RestoreGeneration, basis, open });
    }

    private static async Task<PublicationRow?> Replay(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, string digest, CancellationToken token)
    {
        var previous = (await Rows(connection, tx, "SELECT intent_id,command_hash FROM brickvault.sim_publication_events WHERE command_id=$1",
            row => (Intent: row.GetGuid(0), Hash: row.GetString(1)), token, id)).SingleOrDefault();
        if (previous.Intent == Guid.Empty)
        {
            await RequireOpenIssuer(connection, tx, id, token);
            return null;
        }
        if (previous.Hash != digest) throw new Fault(409, "command_mismatch", "That command ID already identifies another intent.");
        return await Present(connection, tx, await One(connection, tx, previous.Intent, token), token);
    }

    private static async Task<Intent> Change(NpgsqlConnection connection, NpgsqlTransaction tx, Intent row, CancellationToken token,
        Guid? commandId = null, string? digest = null, string? note = null, DateTime? next = null)
    {
        await Exec(connection, tx, """
            UPDATE brickvault.sim_publication_intents SET desired=$2,observed=$3,before_image=$4,affected=$5,attempt_id=$6,
                outcome=$7,state=$8,reason=$9,revision=revision+1,fenced=$10,refresh_requested=$11,
                updated_at=clock_timestamp(),next_eligible_at=$12 WHERE id=$1
            """, token, row.Id, Json(row.Desired), Json(row.Observed), Json(row.Before), Json(row.Affected),
            Nullable(NpgsqlDbType.Uuid, row.AttemptId), Json(row.Outcome), row.State, row.Reason, row.Fenced, row.RefreshRequested,
            Nullable(NpgsqlDbType.TimestampTz, next));
        var result = await One(connection, tx, row.Id, token);
        await AppendEvent(connection, tx, result, token, commandId, digest, note);
        return result;
    }

    private static Task AppendEvent(NpgsqlConnection connection, NpgsqlTransaction tx, Intent row, CancellationToken token,
        Guid? commandId, string? digest, string? note = null) => Exec(connection, tx, """
            INSERT INTO brickvault.sim_publication_events(intent_id,revision,state,reason,command_id,command_hash,attempt_id,outcome,operator_reason)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
            """, token, row.Id, row.Revision, row.State, row.Reason, Nullable(NpgsqlDbType.Uuid, commandId),
        Nullable(NpgsqlDbType.Text, digest), Nullable(NpgsqlDbType.Uuid, row.AttemptId), Json(row.Outcome), Nullable(NpgsqlDbType.Text, note));

    internal static Task LockLocal(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token) =>
        Exec(connection, tx, "SELECT pg_advisory_xact_lock(471139,68)", token);

    private static async Task<Intent> One(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token) =>
        (await Load(connection, tx, "WHERE id=$1", token, id)).SingleOrDefault() ??
        throw new Fault(404, "unknown_publication", "The selected publication intent does not exist.");

    private static Task<List<Intent>> Load(NpgsqlConnection connection, NpgsqlTransaction tx, string filter, CancellationToken token,
        params object[] args) => Rows(connection, tx, "SELECT " + Columns + " FROM brickvault.sim_publication_intents " + filter,
            row => new Intent(row.GetGuid(0), Read<PublicationIntentCommand>(row, 1)!, Read<PublicationBasis>(row, 2)!,
                Read<PublicationListing>(row, 3), Read<PublicationListing>(row, 4), Read<PublicationListing>(row, 5), Read<string[]>(row, 6)!,
                Optional<Guid>(row, 7), Read<PublicationOutcome>(row, 8), row.GetString(9), row.GetString(10), row.GetInt32(11),
                row.GetBoolean(12), row.GetBoolean(13), row.GetDateTime(14), row.GetDateTime(15)), token, args);

    private static T? Read<T>(NpgsqlDataReader row, int field) => row.IsDBNull(field) ? default :
        JsonSerializer.Deserialize<T>(row.GetString(field), Wire.Json);

    private static NpgsqlParameter Json<T>(T value) => Nullable(NpgsqlDbType.Jsonb,
        value is null ? null : JsonSerializer.Serialize(value, Wire.Json));

    private static async Task Exec(NpgsqlConnection connection, NpgsqlTransaction? tx, string sql, CancellationToken token, params object[] args)
    {
        await using var command = Query(connection, tx, sql, args);
        await command.ExecuteNonQueryAsync(token);
    }

    private static Fault Stale() => new(409, "publication_stale", "Publication evidence changed. Reload the current offer and compare again.");
}
