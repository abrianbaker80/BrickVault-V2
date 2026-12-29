using System.Data;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record AddPartPriceGuide(DateTime AsOf, PricingRule? Rule, PricingGuideAttempt? Observation,
    PricingRecommendation? Recommendation, string? Reason);

internal sealed partial class Pricing
{
    internal async Task<AddPartPriceGuide> AddPartGuide(Guid catalogId, int catalogRevision, string currency, CancellationToken token)
    {
        if (catalogId == Guid.Empty || catalogRevision <= 0 || !ValidCurrency(currency))
            throw new Fault(400, "invalid_add_part_suggestion", "Choose a current catalog item and a selling currency.");
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        var asOf = await LocationRegistry.BeginRead(connection, tx, token);
        var catalog = (await Rows(connection, tx, """
            SELECT id,item_type,item_number,condition,color_id,variant,completeness
            FROM brickvault.catalog WHERE id=$1 AND revision=$2 AND integration_eligible
            """, row => (Id: row.GetGuid(0), Type: row.GetString(1), Number: row.GetString(2), Condition: row.GetString(3),
                Color: Optional<int>(row, 4), Variant: Text(row, 5), Completeness: row.GetString(6)), token,
            catalogId, catalogRevision)).SingleOrDefault();
        if (catalog.Id == Guid.Empty)
            throw new Fault(409, "catalog_reconfirmation_required", "Review the current catalog identity before checking its price guide.");
        var rule = await CurrentRule(connection, tx, currency, token);
        if (rule is null) return new(asOf, null, null, null, "rule_required");
        if (catalog.Type == "set") return new(asOf, rule, null, null, "guide_does_not_match_set_contents");
        var condition = catalog.Condition switch { "new" => "N", "used" => "U", _ => "" };
        (string Type, int Color) identity = catalog.Type switch
        {
            "part" when catalog.Color is int color => ("PART", color),
            "minifigure" when (catalog.Color is null or 0) && (catalog.Completeness is "complete" or "not-applicable") => ("MINIFIG", 0),
            _ => ("", -1)
        };
        if (catalog.Variant is not null || !GuideItem(identity.Type, catalog.Number, condition, identity.Color))
            return new(asOf, rule, null, null, "guide_identity_unverified");

        var scope = GuideScope(identity.Type, catalog.Number, condition, identity.Color, rule.GuideType, currency);
        var cached = (await Rows(connection, tx, $"""
            SELECT {GuideFields} {GuideTables} WHERE a.scope=$1 AND g.status='observed'
            ORDER BY g.recorded_at DESC,a.id LIMIT 1
            """, ReadGuideRow, token, Json(scope))).SingleOrDefault();
        if (cached is null) return new(asOf, rule, null, null, "guide_unavailable");
        var validUntil = cached.FinishedAt!.Value.AddHours(rule.MaxAgeHours);
        if (asOf >= validUntil) return new(asOf, rule, cached, null, "guide_expired");
        var input = Statistic(cached.Evidence!, rule.Statistic);
        if (Calculate(input, rule.MultiplierBasisPoints, OfferPriceScale.Digits(currency)) is not int minor || minor > 100_000_000)
            return new(asOf, rule, cached, null, "recommendation_out_of_range");
        var recommendation = new PricingRecommendation(Money(currency, minor), "guide-rule", rule.Id, cached.Id, validUntil, input);
        return new(asOf, rule, cached, recommendation, null);
    }
}
