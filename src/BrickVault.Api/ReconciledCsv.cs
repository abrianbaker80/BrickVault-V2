using System.Globalization;
using System.Text;

namespace BrickVault.Api;

// Control rows use the same columns as the detail rows. Unit prices and identifiers are never added.
internal sealed class ReconciledCsv
{
    private sealed class Control(int columns)
    {
        internal long Rows;
        internal decimal[] Known { get; } = new decimal[columns];
        internal long[] Missing { get; } = new long[columns];
    }

    private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;
    private readonly StreamWriter writer;
    private readonly string scope;
    private readonly string asOf;
    private readonly string? from;
    private readonly string? through;
    private readonly string[] columns;
    private readonly int[] additive;
    private readonly SortedDictionary<string, Control> groups = new(StringComparer.Ordinal);

    internal ReconciledCsv(StreamWriter writer, string scope, DateTime asOf, DateOnly? from, DateOnly? through,
        string[] columns, string[] additiveColumns)
    {
        this.writer = writer;
        this.scope = scope;
        this.asOf = asOf.ToUniversalTime().ToString("O", Invariant);
        this.from = from?.ToString("yyyy-MM-dd", Invariant);
        this.through = through?.ToString("yyyy-MM-dd", Invariant);
        this.columns = columns;
        additive = additiveColumns.Select(name => Array.IndexOf(columns, name)).ToArray();
        if (additive.Any(index => index < 0)) throw new ArgumentException("Unknown additive CSV column.");
    }

    internal Task Header(CancellationToken token) =>
        Write(["row_type", "scope", "snapshot_utc", "effective_from_utc", "effective_through_utc", "currency",
            "currency_minor_digits", "row_count", .. columns], token);

    internal async Task Detail(string? currency, object?[] values, CancellationToken token)
    {
        if (values.Length != columns.Length) throw new ArgumentException("CSV data and header widths differ.");
        string key = currency ?? "";
        if (!groups.TryGetValue(key, out var control)) groups.Add(key, control = new Control(columns.Length));
        control.Rows++;
        foreach (int index in additive)
        {
            if (values[index] is null or DBNull) control.Missing[index]++;
            else control.Known[index] += Convert.ToDecimal(values[index], Invariant);
        }
        await Row("detail", key, 1, values, token);
    }

    internal async Task Finish(CancellationToken token)
    {
        if (groups.Count == 0) groups.Add("", new Control(columns.Length));
        foreach (var (currency, control) in groups)
        {
            var known = new object?[columns.Length];
            var missing = new object?[columns.Length];
            foreach (int index in additive)
            {
                if (control.Rows == 0 || control.Missing[index] < control.Rows) known[index] = control.Known[index];
                missing[index] = control.Missing[index];
            }
            await Row("known_total", currency, control.Rows, known, token);
            await Row("missing_count", currency, null, missing, token);
        }
    }

    private Task Row(string kind, string currency, long? count, object?[] values, CancellationToken token) =>
        Write([kind, scope, asOf, from, through, currency, currency.Length == 0 ? null : OfferPriceScale.Digits(currency),
            count, .. values], token);

    private Task Write(object?[] values, CancellationToken token) =>
        writer.WriteLineAsync(string.Join(',', values.Select(Cell)).AsMemory(), token);

    private static string Cell(object? value)
    {
        if (value is null or DBNull) return "";
        string text = value switch
        {
            DateTime date => date.ToUniversalTime().ToString("O", Invariant),
            bool flag => flag ? "true" : "false",
            IFormattable number => number.ToString(null, Invariant),
            _ => value.ToString()!
        };
        if (value is string)
        {
            // Escape formula-looking text for spreadsheets. Doubling an original leading apostrophe
            // makes the text escape reversible. Actual signed numbers keep their numeric type.
            string trimmed = text.TrimStart();
            if (text.StartsWith('\'') || text.StartsWith('\t') || text.StartsWith('\r') || text.StartsWith('\n') ||
                (trimmed.Length > 0 && "=+-@".Contains(trimmed[0]))) text = "'" + text;
        }
        return "\"" + text.Replace("\"", "\"\"") + "\"";
    }
}
