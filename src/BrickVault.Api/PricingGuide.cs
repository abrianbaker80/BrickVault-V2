using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Pricing
{
    private const string GuideFields = """
        a.id,a.binding_id,a.rule_id,a.scope,COALESCE(g.status,'attempted'),g.evidence,g.failure,c.recorded_at,g.recorded_at
        """;
    private const string GuideTables = """
        FROM brickvault.pricing_guide_attempts a JOIN brickvault.pricing_commands c ON c.id=a.id
        LEFT JOIN brickvault.pricing_guide_results g ON g.attempt_id=a.id
        """;

    internal async Task<PricingGuideAttempt> Refresh(Guid bindingId, PricingRefreshCommand command, CancellationToken token)
    {
        if (command.CommandId == Guid.Empty || command.RuleId == Guid.Empty) throw Invalid();
        await using var connection = await db.OpenConnectionAsync(token);
        // Read attempts are recoverable without sending twice for a retried command. A later command may request another read.
        await using var lease = Query(connection, null, "SELECT pg_advisory_lock(hashtextextended($1::text,471139031))", command.CommandId);
        await lease.ExecuteNonQueryAsync(token);
        try
        {
            PricingGuideAttempt attempt;
            await using (var tx = await connection.BeginTransactionAsync(token))
            {
                await Publication.LockLocal(connection, tx, token);
                if (await Replay(connection, tx, command.CommandId, "refresh", new { bindingId, command }, token))
                {
                    attempt = await GuideById(connection, tx, command.CommandId, token);
                    if (attempt.Status == "attempted")
                        attempt = await FinishGuide(connection, tx, attempt.Id, "interrupted", null, "refresh_interrupted", token);
                    await tx.CommitAsync(token);
                    return attempt;
                }
                await LockBindings(connection, tx, token);
                var binding = await Lookup(connection, tx, bindingId, token);
                if (!binding.Current) throw new Fault(409, "pricing_binding_retired", "Review the current lot binding before refreshing its price guide.");
                var basis = await Publication.Basis(connection, tx, binding.OfferId, token);
                var lot = Identity(binding, basis.Offer);
                if (basis.BindingId != bindingId || !GuideItem(lot) ||
                    !(await ReadOfferScope(connection, tx, binding.OfferId, token)).GuideIdentityVerified)
                    throw new Fault(409, "pricing_guide_identity_unverified", "Confirm the lot's supported catalog identity before refreshing a guide.");
                var rule = await CurrentRule(connection, tx, lot.Currency, token);
                if (rule?.Id != command.RuleId)
                    throw new Fault(409, "pricing_rule_changed", "Open the current currency rule before refreshing a price guide.");
                var scope = GuideScope(lot, rule.GuideType);
                await Register(connection, tx, command.CommandId, "refresh", new { bindingId, command }, token);
                await Exec(connection, tx, """
                    INSERT INTO brickvault.pricing_guide_attempts(id,binding_id,rule_id,scope) VALUES($1,$2,$3,$4)
                    """, token, command.CommandId, bindingId, rule.Id, Json(scope));
                attempt = await GuideById(connection, tx, command.CommandId, token);
                await tx.CommitAsync(token);
            }

            var result = await ReadGuide(attempt.Scope, token);
            await using var completed = await connection.BeginTransactionAsync(CancellationToken.None);
            await Publication.LockLocal(connection, completed, CancellationToken.None);
            attempt = await FinishGuide(connection, completed, attempt.Id, result.Status, result.Evidence, result.Failure, CancellationToken.None);
            await completed.CommitAsync(CancellationToken.None);
            return attempt;
        }
        finally
        {
            await using var unlock = Query(connection, null, "SELECT pg_advisory_unlock(hashtextextended($1::text,471139031))", command.CommandId);
            await unlock.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    private static bool GuideItem(PricingLotIdentity lot) => GuideItem(lot.ItemType, lot.ItemNumber, lot.Condition, lot.ColorId);

    private static bool GuideItem(string itemType, string itemNumber, string condition, int colorId) =>
        itemType is "MINIFIG" or "PART" or "SET" or "BOOK" or "GEAR" or "CATALOG" or "INSTRUCTION" or "UNSORTED_LOT" or "ORIGINAL_BOX" &&
        condition is "N" or "U" && colorId >= 0 && itemNumber is { Length: > 0 and <= 160 } &&
        char.IsAsciiLetterOrDigit(itemNumber[0]) && itemNumber.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_' or '.');

    private static PricingGuideScope GuideScope(PricingLotIdentity offer, string guideType) =>
        GuideScope(offer.ItemType, offer.ItemNumber, offer.Condition, offer.ColorId, guideType, offer.Currency);

    private static PricingGuideScope GuideScope(string itemType, string itemNumber, string condition, int colorId, string guideType, string currency) =>
        new(Source, itemType, itemNumber, condition, colorId, guideType, currency,
            itemType == "SET" ? "set-completeness-box-instructions-unspecified" : "item-condition-color");

    private async Task<(string Status, PricingGuideEvidence? Evidence, string? Failure)> ReadGuide(PricingGuideScope scope, CancellationToken token)
    {
        if (!Publication.TargetConfigured(out var port, out var store)) return ("failed", null, "simulator_not_configured");
        using var simulator = new SimulatedStoreClient(port, new MarketplaceAdmission(db));
        var path = string.Create(CultureInfo.InvariantCulture,
            $"items/{scope.ItemType.ToLowerInvariant()}/{Uri.EscapeDataString(scope.ItemNumber)}/price?color_id={scope.ColorId}&guide_type={scope.GuideType}&new_or_used={scope.Condition}&currency_code={scope.Currency}");
        try
        {
            var response = await simulator.Send(HttpMethod.Get, path, null, MarketplaceCallKind.Background, token, store);
            if (response.Failure is { } failed) return ("failed", null, failed);
            if (response.StatusCode != 200 || response.Bytes is null) return ("failed", null, "guide_http_error");
            if (!Publication.TargetConfigured(out var portAfter, out var storeAfter) || portAfter != port || storeAfter != store)
                return ("failed", null, "simulator_configuration_changed");
            return ParseGuide(response.Bytes, scope);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { return ("interrupted", null, "refresh_interrupted"); }
    }

    internal static (string Status, PricingGuideEvidence? Evidence, string? Failure) ParseGuide(byte[] bytes, PricingGuideScope scope)
    {
        try
        {
            using var document = JsonDocument.Parse(bytes, new JsonDocumentOptions { AllowDuplicateProperties = false, MaxDepth = 12 });
            var data = document.RootElement.GetProperty("data");
            var item = data.GetProperty("item");
            if (item.GetProperty("no").GetString() != scope.ItemNumber ||
                item.GetProperty("type").GetString() != scope.ItemType ||
                data.GetProperty("currency_code").GetString() != scope.Currency ||
                data.GetProperty("new_or_used").GetString() != scope.Condition)
                return ("failed", null, "guide_scope_mismatch");
            var count = data.GetProperty("unit_quantity").GetInt32();
            var quantity = data.GetProperty("total_quantity").GetInt32();
            if (count == 0 && quantity == 0) return ("unavailable", null, "guide_has_no_samples");
            if (count <= 0 || quantity < count) return ("failed", null, "guide_invalid_response");
            var min = data.GetProperty("min_price").GetString();
            var max = data.GetProperty("max_price").GetString();
            var avg = data.GetProperty("avg_price").GetString();
            var weighted = data.GetProperty("qty_avg_price").GetString();
            if (!ReadPrice(min, out var minimum) || !ReadPrice(max, out var maximum) ||
                !ReadPrice(avg, out var average) || !ReadPrice(weighted, out var quantityWeighted) ||
                minimum > average || average > maximum || minimum > quantityWeighted || quantityWeighted > maximum)
                return ("failed", null, "guide_invalid_response");
            return ("observed", new(min!, max!, avg!, weighted!, count, quantity), null);
        }
        catch (Exception error) when (error is JsonException or InvalidOperationException or KeyNotFoundException or FormatException)
        {
            return ("failed", null, "guide_invalid_response");
        }
    }

    private static async Task<PricingGuideAttempt> FinishGuide(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        string status, PricingGuideEvidence? evidence, string? failure, CancellationToken token)
    {
        await Exec(connection, tx, """
            INSERT INTO brickvault.pricing_guide_results (attempt_id,status,evidence,failure) VALUES($1,$2,$3,$4)
            """, token, id, status, evidence is null ? Nullable(NpgsqlDbType.Jsonb, null) : Json(evidence),
            Nullable(NpgsqlDbType.Text, failure));
        return await GuideById(connection, tx, id, token);
    }

    private static async Task<(PricingGuideAttempt? Latest, PricingGuideAttempt? Known)> CurrentGuide(NpgsqlConnection connection,
        NpgsqlTransaction tx, Guid bindingId, PricingGuideScope? scope, CancellationToken token)
    {
        if (scope is null) return (null, null);
        var results = await Rows(connection, tx, $"""
            (SELECT {GuideFields} {GuideTables} WHERE a.binding_id=$1 AND a.scope=$2
             ORDER BY c.recorded_at DESC,a.id LIMIT 1)
            UNION ALL
            (SELECT {GuideFields} {GuideTables} WHERE a.binding_id=$1 AND a.scope=$2 AND g.status='observed'
             ORDER BY g.recorded_at DESC,a.id LIMIT 1)
            """, ReadGuideRow, token, bindingId, Json(scope));
        // Use an explicit role per query row so the database may choose either branch's execution order.
        var latest = results.OrderByDescending(row => row.AttemptedAt).ThenBy(row => row.Id).FirstOrDefault();
        var known = results.Where(row => row.Status == "observed").OrderByDescending(row => row.FinishedAt).ThenBy(row => row.Id).FirstOrDefault();
        return (latest, known);
    }

    private static async Task<PricingGuideAttempt> GuideById(NpgsqlConnection connection, NpgsqlTransaction tx, Guid id,
        CancellationToken token) => (await Rows(connection, tx,
        $"SELECT {GuideFields} {GuideTables} WHERE a.id=$1", ReadGuideRow, token, id)).Single();

    private static PricingGuideAttempt ReadGuideRow(NpgsqlDataReader row) => new(row.GetGuid(0), row.GetGuid(1), row.GetGuid(2),
        Read<PricingGuideScope>(row, 3)!, row.GetString(4), Read<PricingGuideEvidence>(row, 5), Text(row, 6), row.GetDateTime(7),
        Optional<DateTime>(row, 8));
}
