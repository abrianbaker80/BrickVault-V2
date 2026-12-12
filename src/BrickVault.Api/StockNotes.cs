using System.Text.Json.Serialization;
using Npgsql;

namespace BrickVault.Api;

internal sealed record StockNotes([property: JsonRequired] string? Grade, [property: JsonRequired] string BuyerNote,
    [property: JsonRequired] string PrivateNote)
{
    internal bool Valid => (Grade is null or "New: Never Assembled" or "New: Assembled" or
        "Used: Excellent" or "Used: Good" or "Used: Fair" or "Used: Poor") &&
        ValidText(BuyerNote) && ValidText(PrivateNote) &&
        (Grade is not null || BuyerNote.Length > 0 || PrivateNote.Length > 0);

    private static bool ValidText(string? value) => value is { Length: <= 512 } && value.Trim() == value &&
        !value.StartsWith('\uFEFF') && !value.EndsWith('\uFEFF') && !value.Any(c => char.IsControl(c) && c != '\n');

    private static string? Text(NpgsqlDataReader row, string name) => row[name] as string;

    internal static StockNotes? Read(NpgsqlDataReader row)
    {
        var grade = Text(row, "figure_grade");
        var buyer = Text(row, "buyer_note");
        var local = Text(row, "private_note");
        return grade is null && buyer is null && local is null ? null : new(grade, buyer ?? "", local ?? "");
    }
}
