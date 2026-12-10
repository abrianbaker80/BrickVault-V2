using System.Data;
using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Pricing(NpgsqlDataSource db)
{
    private const string Rounding = "half-away-from-zero";
    private const string Source = "bricklink-simulator";
    private const int MaxSelection = 50;
    private const string RuleFields = """
        r.id,r.currency,r.revision,r.guide_type,r.statistic,r.multiplier_basis_points,r.max_age_hours,r.rounding,r.reason,c.recorded_at
        """;
    private const string ControlFields = "p.id,p.binding_id,p.revision,p.currency,p.override_minor,p.locked,p.reason,c.recorded_at";
    private sealed record Binding(Guid Id, Guid OfferId, string InventoryId, DateTime EffectiveAt, DateTime? RetiredAt)
    {
        internal bool Current => RetiredAt is null;
    }
    private sealed record Decision(PricingLot Row, PublicationBasis Basis, string PublicationToken, string Fingerprint);
    private sealed record OfferScope(bool PriceVerified, bool GuideIdentityVerified);

    internal async Task<PricingPage> Page(Guid? after, int limit, CancellationToken token)
    {
        CheckPage(after, limit);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var ids = await Rows(connection, tx, """
            SELECT id FROM brickvault.current_sim_lot_bindings WHERE ($1::uuid IS NULL OR id>$1) ORDER BY id LIMIT $2
            """, row => row.GetGuid(0), token, Nullable(NpgsqlDbType.Uuid, after), limit + 1);
        var now = DateTime.UtcNow;
        var lots = new List<PricingLot>();
        foreach (var id in ids.Take(limit))
            lots.Add((await Current(connection, tx, await Lookup(connection, tx, id, token), now, token)).Row);
        var rules = await Rows(connection, tx, $"""
            SELECT DISTINCT ON (r.currency) {RuleFields}
            FROM brickvault.pricing_rules r JOIN brickvault.pricing_commands c ON c.id=r.id
            ORDER BY r.currency,r.revision DESC
            """, ReadRule, token);
        return new(now, rules, lots, ids.Count > limit ? ids[limit-1] : null, await RecentBatches(connection, tx, token));
    }

    internal async Task<IReadOnlyList<PricingRule>> Rules(string currency, int? before, int limit, CancellationToken token)
    {
        CheckPage(null, limit);
        if (!ValidCurrency(currency) || before is < 1) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        return await Rows(connection, null, $"""
            SELECT {RuleFields}
            FROM brickvault.pricing_rules r JOIN brickvault.pricing_commands c ON c.id=r.id
            WHERE r.currency=$1 AND ($2::integer IS NULL OR r.revision<$2) ORDER BY r.revision DESC LIMIT $3
            """, ReadRule, token, currency, Nullable(NpgsqlDbType.Integer, before), limit);
    }

    internal async Task<PricingRule> SaveRule(PricingRuleCommand command, CancellationToken token)
    {
        if (!ValidCurrency(command.Currency) || command.ExpectedRevision < 0 || command.GuideType is not ("sold" or "stock") ||
            command.Statistic is not ("minimum" or "maximum" or "average" or "quantity-weighted") ||
            command.MultiplierBasisPoints is < 1 or > 100000 || command.MaxAgeHours is < 1 or > 8760 ||
            !PublicationRules.ValidReason(command.Reason)) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Publication.LockLocal(connection, tx, token);
        var recorded = await Replay(connection, tx, command.CommandId, "rule", command, token);
        if (!recorded)
        {
            var latest = await CurrentRule(connection, tx, command.Currency, token);
            if (command.ExpectedRevision != (latest?.Revision ?? 0)) throw Fault.Conflict();
            await Register(connection, tx, command.CommandId, "rule", command, token);
            await Exec(connection, tx, """
                INSERT INTO brickvault.pricing_rules (id,currency,revision,guide_type,statistic,multiplier_basis_points,max_age_hours,rounding,reason)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
                """, token, command.CommandId, command.Currency, command.ExpectedRevision + 1, command.GuideType, command.Statistic,
                command.MultiplierBasisPoints, command.MaxAgeHours, Rounding, command.Reason);
        }
        var result = (await Rows(connection, tx, $"""
            SELECT {RuleFields} FROM brickvault.pricing_rules r JOIN brickvault.pricing_commands c ON c.id=r.id WHERE r.id=$1
            """, ReadRule, token, command.CommandId)).Single();
        await tx.CommitAsync(token);
        return result;
    }

    internal async Task<PricingControl> SaveControl(Guid bindingId, PricingControlCommand command, CancellationToken token)
    {
        if (command.ExpectedRevision < 0 || command.OverrideMinor is <= 0 || !PublicationRules.ValidReason(command.Reason))
            throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Publication.LockLocal(connection, tx, token);
        if (!await Replay(connection, tx, command.CommandId, "control", new { bindingId, command }, token))
        {
            await LockBindings(connection, tx, token);
            var binding = await Lookup(connection, tx, bindingId, token);
            if (!binding.Current) throw new Fault(409, "pricing_binding_retired", "Review the current lot binding before setting its price controls.");
            var baseline = await Publication.Basis(connection, tx, binding.OfferId, token);
            var control = await CurrentControl(connection, tx, bindingId, token);
            if (command.ExpectedRevision != (control?.Revision ?? 0)) throw Fault.Conflict();
            if (await Any(connection, tx, """
                SELECT EXISTS(SELECT FROM brickvault.sim_publication_intents
                    WHERE binding_id=$1 AND fenced AND command->'terms'->>'unitPriceMinor' IS NOT NULL)
                """, token, bindingId))
                throw new Fault(409, "pricing_write_in_progress", "Review the unresolved publication attempt before changing this lot's price controls.");
            await Register(connection, tx, command.CommandId, "control", new { bindingId, command }, token);
            await Exec(connection, tx, """
                INSERT INTO brickvault.pricing_controls (id,binding_id,revision,currency,override_minor,locked,reason)
                VALUES($1,$2,$3,$4,$5,$6,$7)
                """, token, command.CommandId, bindingId, command.ExpectedRevision + 1, baseline.Offer.Currency,
                Nullable(NpgsqlDbType.Integer, command.OverrideMinor), command.Locked, command.Reason);
        }
        var result = await ControlById(connection, tx, command.CommandId, token);
        await tx.CommitAsync(token);
        return result;
    }

    private static async Task<Decision> Current(NpgsqlConnection connection, NpgsqlTransaction tx, Binding binding, DateTime now,
        CancellationToken token)
    {
        var basis = await Publication.Basis(connection, tx, binding.OfferId, token);
        var offer = basis.Offer;
        var identity = Identity(binding, offer);
        var control = await CurrentControl(connection, tx, binding.Id, token);
        var rule = await CurrentRule(connection, tx, identity.Currency, token);
        var observed = await Observed(connection, tx, binding, token);
        var confirmed = await Confirmed(connection, tx, binding, token);
        var guide = rule is null ? null : GuideScope(identity, rule.GuideType);
        var attempts = await CurrentGuide(connection, tx, binding.Id, guide, token);
        var known = attempts.Known;
        var reasons = new List<string>();
        PricingRecommendation? recommendation = null;
        var scope = await ReadOfferScope(connection, tx, binding.OfferId, token);
        if (control?.Locked == true) reasons.Add("price_locked");
        if (control?.Override is { } manual)
            recommendation = new(manual, "manual-override", control.Id, null, null, null);
        else if (rule is null) reasons.Add("rule_required");
        else if (!scope.GuideIdentityVerified || !GuideItem(identity)) reasons.Add("guide_identity_unverified");
        else if (guide!.Coverage != "item-condition-color") reasons.Add("guide_does_not_match_set_contents");
        else if (known is null) reasons.Add("guide_unavailable");
        else
        {
            var validUntil = known.FinishedAt!.Value.AddHours(rule.MaxAgeHours);
            var input = Statistic(known.Evidence!, rule.Statistic);
            if (now >= validUntil) reasons.Add("guide_expired");
            else if (Calculate(input, rule.MultiplierBasisPoints, identity.Scale) is int minor)
                recommendation = new(new(identity.Currency, identity.Scale, minor), "guide-rule", rule.Id, known.Id, validUntil, input);
            else reasons.Add("recommendation_out_of_range");
        }
        if (!binding.Current || basis.BindingId != binding.Id) reasons.Add("binding_changed");
        if (identity.Currency != "USD") reasons.Add("publication_currency_unsupported");
        else if (!offer.Eligible) reasons.Add("publication_offer_unverified");
        if (basis.Baseline?.Terms.UnitPriceMinor is null) reasons.Add("listing_price_unverified");
        var open = await Any(connection, tx, """
            SELECT EXISTS(SELECT FROM brickvault.sim_publication_intents
                WHERE offer_id=$1 AND (fenced OR state IN ('queued','blocked')))
            """, token, binding.OfferId);
        if (open) reasons.Add("publication_already_open");
        if (identity.Currency == "USD" && basis.Baseline?.Terms.UnitPriceMinor == recommendation?.Price.Minor && recommendation is not null)
            reasons.Add("price_already_matches");
        var locations = await Locations(connection, tx, binding.OfferId, token);
        var row = new PricingLot(identity, binding.Current,
            OfferPriceScale.CanInterpret(identity.Currency, scope.PriceVerified) ? Money(identity.Currency, offer.UnitPriceMinor) : null,
            control, rule, attempts.Latest, known, recommendation, observed, confirmed, locations, reasons);
        var publicationToken = await Publication.AuthorizationToken(connection, tx, basis, token);
        var fingerprint = PublicationRules.Digest(new { publicationToken, Current = binding.Current, Control = control?.Id, recommendation, reasons });
        return new(row, basis, publicationToken, fingerprint);
    }

    private static Task<List<string>> Locations(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offer, CancellationToken token) =>
        Rows(connection, tx, """
            SELECT DISTINCT l.code::text
            FROM brickvault.current_offer_backing b JOIN brickvault.current_placement_stock p ON p.id=b.placement_id
            JOIN brickvault.locations l ON l.id=p.location_id WHERE b.offer_id=$1 ORDER BY 1
            """, row => row.GetString(0), token, offer);

    private static PricingLotIdentity Identity(Binding binding, PublicationOffer offer) =>
        new(binding.Id, binding.OfferId, binding.InventoryId, offer.ItemType, offer.ItemNumber, offer.Condition, offer.ColorId,
            offer.Completeness, offer.SetContents, offer.Currency, OfferPriceScale.Digits(offer.Currency));

    private static async Task<OfferScope> ReadOfferScope(NpgsqlConnection connection, NpgsqlTransaction tx, Guid offer,
        CancellationToken token) => (await Rows(connection, tx, """
        SELECT price_scale_verified, integration_eligible AND current_revision AND confirmed_origin AND variant IS NULL
            AND condition IN ('new','used') AND
            (color_state='known' OR item_type='set' AND color_state='not-applicable')
        FROM brickvault.read_offer_evidence(ARRAY[$1::uuid])
        """, row => new OfferScope(row.GetBoolean(0), row.GetBoolean(1)), token, offer)).Single();

    private static async Task<Binding> Lookup(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, CancellationToken token) =>
        (await Rows(connection, tx, """
            SELECT b.id,b.offer_id,b.inventory_id::text,b.effective_at,r.retired_at
            FROM brickvault.sim_lot_bindings b LEFT JOIN brickvault.sim_lot_binding_retirements r ON r.binding_id=b.id WHERE b.id=$1
            """, row => new Binding(row.GetGuid(0), row.GetGuid(1), row.GetString(2), row.GetDateTime(3), Optional<DateTime>(row, 4)),
            token, id)).SingleOrDefault()
        ?? throw new Fault(404, "unknown_pricing_lot", "The selected pricing lot was not found.");

    private static async Task<PricingRule?> CurrentRule(NpgsqlConnection connection, NpgsqlTransaction tx, string currency,
        CancellationToken token) =>
        (await Rows(connection, tx, $"""
            SELECT {RuleFields} FROM brickvault.pricing_rules r JOIN brickvault.pricing_commands c ON c.id=r.id
            WHERE r.currency=$1 ORDER BY r.revision DESC LIMIT 1
            """, ReadRule, token, currency)).SingleOrDefault();

    private static PricingRule ReadRule(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetString(1), row.GetInt32(2),
        row.GetString(3), row.GetString(4), row.GetInt32(5), row.GetInt32(6), row.GetString(7), row.GetString(8), row.GetDateTime(9));

    private static async Task<PricingControl> ControlById(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        CancellationToken token) =>
        (await Rows(connection, tx, $"""
            SELECT {ControlFields} FROM brickvault.pricing_controls p JOIN brickvault.pricing_commands c ON c.id=p.id WHERE p.id=$1
            """, ReadControl, token, id)).Single();

    private static async Task<PricingControl?> CurrentControl(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        CancellationToken token) =>
        (await Rows(connection, tx, $"""
            SELECT {ControlFields} FROM brickvault.pricing_controls p JOIN brickvault.pricing_commands c ON c.id=p.id
            WHERE p.binding_id=$1 ORDER BY p.revision DESC LIMIT 1
            """, ReadControl, token, id)).SingleOrDefault();

    private static PricingControl ReadControl(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetGuid(1), row.GetInt32(2),
        row.IsDBNull(4) ? null : Money(row.GetString(3), row.GetInt32(4)), row.GetBoolean(5), row.GetString(6), row.GetDateTime(7));

    private static PricingMoney Money(string currency, int minor) => new(currency, OfferPriceScale.Digits(currency), minor);

    internal static int? Calculate(string input, int multiplier, int scale)
    {
        if (!ReadPrice(input, out var amount)) return null;
        var factor = scale switch { 0 => 1m, 2 => 100m, 3 => 1000m, 4 => 10000m, _ => throw new ArgumentOutOfRangeException(nameof(scale)) };
        var rounded = decimal.Round(amount * multiplier / 10000m * factor, 0, MidpointRounding.AwayFromZero);
        return rounded is > 0 and <= int.MaxValue ? (int)rounded : null;
    }

    private static bool ReadPrice(string? input, out decimal value) =>
        decimal.TryParse(input, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out value) &&
        value is >= 0 and <= 1000000000m && input is { Length: <= 20 };

    private static bool ValidCurrency(string? currency) => currency is { Length: 3 } && currency.All(c => c is >= 'A' and <= 'Z');

    private static string Statistic(PricingGuideEvidence evidence, string statistic) => statistic switch
    {
        "minimum" => evidence.Minimum,
        "maximum" => evidence.Maximum,
        "average" => evidence.Average,
        "quantity-weighted" => evidence.QuantityWeighted,
        _ => throw new InvalidOperationException("Unrecognized pricing statistic.")
    };

    private static async Task<bool> Replay<T>(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, string kind, T command,
        CancellationToken token)
    {
        if (id == Guid.Empty) throw Invalid();
        var stored = (await Rows(connection, tx, "SELECT kind,digest FROM brickvault.pricing_commands WHERE id=$1",
            row => (Kind: row.GetString(0), Digest: row.GetString(1)), token, id)).SingleOrDefault();
        if (stored == default) return false;
        if (stored.Kind != kind || stored.Digest != PublicationRules.Digest(command))
            throw new Fault(409, "command_mismatch", "That command ID identifies a different pricing action.");
        return true;
    }

    private static Task Register<T>(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id, string kind, T command,
        CancellationToken token) => Exec(connection, tx, "INSERT INTO brickvault.pricing_commands (id,kind,digest) VALUES($1,$2,$3)",
            token, id, kind, PublicationRules.Digest(command));

    private static Task LockBindings(NpgsqlConnection connection, NpgsqlTransaction tx, CancellationToken token) =>
        Exec(connection, tx, "SELECT pg_advisory_xact_lock(471139,66)", token);

    private static async Task<bool> Any(NpgsqlConnection connection, NpgsqlTransaction tx, string sql, CancellationToken token,
        params object[] args)
    {
        await using var query = Query(connection, tx, sql, args);
        return await query.ExecuteScalarAsync(token) is true;
    }

    private static async Task Exec(NpgsqlConnection connection, NpgsqlTransaction tx, string sql, CancellationToken token,
        params object[] args)
    {
        await using var query = Query(connection, tx, sql, args);
        await query.ExecuteNonQueryAsync(token);
    }

    private static NpgsqlParameter Json<T>(T value) => Nullable(NpgsqlDbType.Jsonb, JsonSerializer.Serialize(value, Wire.Json));
    private static T? Read<T>(NpgsqlDataReader row, int ordinal) => row.IsDBNull(ordinal) ? default :
        JsonSerializer.Deserialize<T>(row.GetString(ordinal), Wire.Json);
    private static string? Text(NpgsqlDataReader row, int ordinal) => row.IsDBNull(ordinal) ? null : row.GetString(ordinal);
    private static Fault Invalid() => new(400, "invalid_pricing", "Check the pricing command, currency, supported values and selection.");
    private static void CheckPage(Guid? cursor, int limit)
    {
        if (cursor == Guid.Empty || limit is < 1 or > 50) throw Invalid();
    }
}
