using System.Data;
using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;
using Npgsql;
using static BrickVault.Api.Database;
using static BrickVault.Api.FinancialMoney;

namespace BrickVault.Api;

internal sealed partial class FinancialReports(NpgsqlDataSource db)
{
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private static string? String(NpgsqlDataReader row, int index) => row.IsDBNull(index) ? null : row.GetString(index);
    private static DateTime Utc(DateOnly day) => day.ToDateTime(TimeOnly.MinValue, DateTimeKind.Utc);
    private static string Id(long id) => id.ToString(CultureInfo.InvariantCulture);

    internal static (DateTime Start, DateTime End) Range(DateOnly from, DateOnly through)
    {
        if (from.Year < 1900 || through == DateOnly.MaxValue || through < from || through.DayNumber-from.DayNumber > 365)
            throw new Fault(400, "financial_date_range", "Choose an inclusive UTC date range of up to 366 days.");
        return (Utc(from), Utc(through.AddDays(1)));
    }

    internal async Task<FinancialReport> Read(DateOnly from, DateOnly through, CancellationToken token)
    {
        var (start, end) = Range(from, through);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await Migration.CheckWithin(connection, tx, token);
        var opening = new List<FinancialOpeningPosition>();
        await foreach (var row in OpeningValuation.Read(connection, tx, token)) opening.Add(row.Position);
        var (asOf,facts,orderIds,orders,commercial,history) = await ReadOrders(connection,tx,start,end,token);
        var attributed = await AllocateShared(connection, tx, facts, commercial,orderIds, start, end, history,token);
        var (purchases, batches) = LayerTotals(facts, attributed, orders);
        var totals = CurrencyTotals(orders);
        facts.AddRange(attributed);
        facts.AddRange(await PurchaseFacts(connection, tx, start, end, token));
        var inventory = await Inventory(connection, tx, token);
        var finished = await BuildProjects.FinishedValues(connection, tx, token);
        // The sole output can be lost outside the requested period. Its absence
        // from both stock and dated facts cannot establish client compatibility.
        await using var custody = Query(connection, tx, "SELECT EXISTS (SELECT FROM brickvault.project_output_dispositions)");
        var hasDispositions = (bool)(await custody.ExecuteScalarAsync(token))!;
        var estimates = await Estimates(connection, tx, token);
        var contexts = await Contexts(connection, tx, orderIds, token);
        var invoices = await InvoiceCandidates(connection,tx,token);
        await tx.CommitAsync(token);
        return new(from, through, asOf, facts.OrderBy(f => f.OccurredAt).ThenBy(f => f.EvidenceId).ThenBy(f => f.Kind).ToArray(),
            orders, purchases, batches, totals, inventory, opening, estimates, contexts,invoices, finished.Count == 0 ? null : finished, hasDispositions);
    }

    internal async Task<(DateTime AsOf,IReadOnlyList<FinancialOrderTotal> OrderTotals)> ReadOrderTotals(
        DateOnly from, DateOnly through, CancellationToken token)
    {
        var (start,end) = Range(from,through);
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead,token);
        await Migration.CheckWithin(connection,tx,token);
        var (asOf,_,_,totals,_,_) = await ReadOrders(connection,tx,start,end,token);
        await tx.CommitAsync(token);
        return (asOf,totals);
    }

    private static async Task<(DateTime AsOf,List<FinancialFact> Facts,long[] OrderIds,List<FinancialOrderTotal> Totals,
        List<FinancialFact> Commercial,SaleHistory History)> ReadOrders(NpgsqlConnection connection,NpgsqlTransaction tx,DateTime start,
            DateTime end,CancellationToken token)
    {
        await using var clock = Query(connection,tx,"SELECT transaction_timestamp()");
        var asOf = (DateTime)(await clock.ExecuteScalarAsync(token))!;
        var facts = await OrderFacts(connection,tx,start,end,token);
        static long[] FactOrders(IEnumerable<FinancialFact> source) => source.Where(f=>f.OrderId is not null)
            .Select(f=>long.Parse(f.OrderId!,CultureInfo.InvariantCulture)).Distinct().ToArray();
        // A statement can confirm a coupon today while its own cash evidence
        // belongs to the statement's earlier effective period.
        var observed = await Rows(connection,tx,"""
            SELECT DISTINCT order_id FROM brickvault.financial_settlement_entries
            WHERE kind='pass-through' AND amount>0 AND recorded_at >= $1 AND recorded_at < $2
            """,r=>r.GetInt64(0),token,start,end);
        var history = await FinishedSales(connection,tx,start,end,FactOrders(facts).Union(observed).ToArray(),token);
        facts.AddRange(history.Direct);
        var candidates = FactOrders(facts.Concat(history.Attributed)).Union(observed).ToArray();
        var commercial = candidates.Length == 0 ? [] : await OrderTerms(connection,tx,end,token,candidates);
        facts.AddRange(commercial.Where(row=>row.OccurredAt>=start));
        var ids = FactOrders(facts.Concat(history.Attributed));
        var coverage = await Coverage(connection,tx,ids,end,token);
        foreach (var order in history.Units.GroupBy(u=>u.Line.OrderId!))
        {
            var materialCurrencies=order.SelectMany(u=>u.Currencies).Distinct().ToArray();
            var multiple=materialCurrencies.Concat(order.Select(u=>u.Line.Currency!)).Distinct().Count()>1;
            var basisMissing=order.Any(u=>u.MissingBasis);
            var witness=coverage.FirstOrDefault(row=>row.OrderId==order.Key);
            if (witness is null) continue;
            foreach(var currency in materialCurrencies)
                if (!coverage.Any(row=>row.OrderId==order.Key && row.Currency==currency))
                    coverage.Add(witness with {Currency=currency});
            for (var index=0;index<coverage.Count;index++)
            {
                var row=coverage[index];
                if (row.OrderId==order.Key)
                    coverage[index]=row with {MissingBasis=row.MissingBasis || basisMissing,CrossCurrency=row.CrossCurrency || multiple};
            }
        }
        return (asOf,facts,ids,OrderTotals(facts,coverage,commercial),commercial,history);
    }

    internal async Task<Receipt> RecordSettlement(FinancialSettlementCommand cmd, Guid correlation, CancellationToken token)
    {
        if (cmd.CommandId == Guid.Empty || cmd.ExpectedRevision < 1 || !long.TryParse(cmd.OrderId, NumberStyles.None,
                CultureInfo.InvariantCulture, out var order) || order < 1 || Id(order) != cmd.OrderId ||
            cmd.Kind is not ("marketplace-fee" or "payment-fee" or "seller-other" or "other-expense" or "pass-through") ||
            cmd.Currency is null || !Regex.IsMatch(cmd.Currency, "\\A[A-Z]{3}\\z") ||
            cmd.Amount < 0 || cmd.Amount >= 1000000000m || decimal.Round(cmd.Amount,4) != cmd.Amount ||
            cmd.EffectiveDate.Year < 1900 || cmd.EffectiveDate > DateOnly.FromDateTime(DateTime.UtcNow) ||
            !Text(cmd.ExternalReference, 160) || !Text(cmd.Evidence, 500))
            throw Fault.Invalid();

        var digest = SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(cmd, Json));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        if (await CommandJournal.Replay(connection, tx, cmd.CommandId, digest, token) is { } replay) return replay;
        await using (var guard = Query(connection, tx, "SELECT pg_advisory_xact_lock(471139,65)"))
            await guard.ExecuteNonQueryAsync(token);
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.financial_settlement_entries
              (id,order_id,revision,kind,currency,amount,effective_date,external_reference,evidence)
            SELECT $1,q.order_id,q.revision,$4,$5,round($6,4),$7,$8,$9
            FROM brickvault.fulfillment_order_queue q
            WHERE q.order_id=$2 AND q.revision=$3 AND q.contents_trusted
            """, cmd.CommandId, order, cmd.ExpectedRevision, cmd.Kind, cmd.Currency, cmd.Amount,
            cmd.EffectiveDate, cmd.ExternalReference, cmd.Evidence);
        try
        {
            if (await insert.ExecuteNonQueryAsync(token) != 1)
                throw new Fault(409, "financial_order_changed", "Reload the order evidence and check the settlement entry again.");
        }
        catch (PostgresException ex) when (ex.SqlState == PostgresErrorCodes.UniqueViolation)
        {
            throw new Fault(409, "financial_reference_already_recorded", "This external reference already has a receipt for that entry type.");
        }
        var receipt = new Receipt(cmd.CommandId, cmd.CommandId, 1, "financial-settlement", correlation);
        await CommandJournal.Append(connection, tx, receipt, digest, null, token);
        await tx.CommitAsync(token);
        return receipt;
    }

    private static bool Text(string? value, int length) =>
        value is { Length: > 0 } && value.Length <= length && value == value.Trim() && !value.Any(char.IsControl);

    private static Task<List<FinancialOrderContext>> Contexts(NpgsqlConnection connection, NpgsqlTransaction tx,
        long[] orders, CancellationToken token) => Rows(connection, tx, """
        SELECT q.order_id,q.revision,EXISTS(SELECT FROM brickvault.financial_order_handoffs e
            WHERE e.order_id=q.order_id)
        FROM brickvault.fulfillment_order_queue q WHERE q.order_id=ANY($1::bigint[]) AND q.revision IS NOT NULL
        ORDER BY q.order_id DESC
        """, r => new FinancialOrderContext(Id(r.GetInt64(0)), r.GetInt32(1), r.GetBoolean(2)), token, orders);
}
