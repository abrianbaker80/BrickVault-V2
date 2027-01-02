using System.Net;
using System.Text;

namespace BrickVault.Api;

internal sealed record PaidParcel(string Carrier, string Service, string Purchase, decimal Amount, string Currency, string Tracking);

internal static class FulfillmentPrint
{
    internal static byte[] Render(string kind, string order, int revision, string paper, Guid document,
        FulfillmentParcel? parcel, FulfillmentDestination? destination, IReadOnlyList<ShippingLine> lines, PaidParcel? paid, bool openingStock = false,
        bool separateFinished = false)
    {
        var title = kind switch { "pick" => "Pick list", "packing" => "Packing slip", "postage" => "Postage record", _ => throw Fault.Invalid() };
        if (paper is not ("Letter" or "A4")) throw Fault.Invalid();
        static string E(string value) => WebUtility.HtmlEncode(value);
        var html = new StringBuilder("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>");
        html.Append(title).Append(" · Order ").Append(E(order)).Append("</title><style>")
            .Append("@page{size:").Append(paper).Append(";margin:16mm}*{box-sizing:border-box}body{font:11pt system-ui,sans-serif;color:#161616;margin:0}")
            .Append("main{max-width:184mm;margin:auto}h1{font-size:20pt;margin:0 0 3mm}h2{font-size:13pt}address{font-style:normal;white-space:pre-line}table{width:100%;border-collapse:collapse;margin:5mm 0}th,td{text-align:left;vertical-align:top;border-bottom:1px solid #aaa;padding:2mm;overflow-wrap:anywhere}th{white-space:nowrap;overflow-wrap:normal}thead{display:table-header-group}tr{break-inside:avoid}footer{font-size:9pt;overflow-wrap:anywhere}p,address{overflow-wrap:anywhere}@media screen{body{padding:5vw}}")
            .Append("</style><main><h1>").Append(title).Append("</h1><p>Order ").Append(E(order)).Append(" · revision ").Append(revision).Append("</p>");
        if (separateFinished && kind == "pick")
            html.Append("<p><strong>Finished items are separate.</strong> This list excludes finished builds. Check their reservations in Pick and pack before handoff.</p>");
        if (openingStock && kind == "pick")
            html.Append("<p><strong>Opening stock snapshot.</strong> Check current quantities in Pick and pack before moving pieces.</p>");
        if (parcel is not null)
        {
            html.Append("<p>Parcel ").Append(E(parcel.Label)).Append(" · version ").Append(parcel.PackVersion);
            if (kind != "packing") html.Append(" · tote ").Append(E(parcel.ToteCode));
            html.Append("</p>");
        }
        if (destination is not null)
            html.Append("<h2>Ship to</h2><address>").Append(E(destination.Address.Recipient!)).Append('\n')
                .Append(E(destination.Address.Full!)).Append('\n').Append(E(destination.Address.CountryCode!)).Append("</address>");
        if (paid is not null)
            html.Append("<p>").Append(E(paid.Carrier)).Append(" · ").Append(E(paid.Service)).Append("<br>Tracking number ")
                .Append(E(paid.Tracking)).Append("<br>Purchase reference ").Append(E(paid.Purchase))
                .Append("<br>Actual postage ").Append(E(paid.Currency)).Append(' ')
                .Append(paid.Amount.ToString("0.00##", System.Globalization.CultureInfo.InvariantCulture)).Append("</p>");
        html.Append("<table><thead><tr>");
        if (kind == "pick") html.Append("<th>Bin</th>");
        html.Append("<th>Item</th><th>Color ID</th><th>Condition</th><th>Quantity</th></tr></thead><tbody>");
        foreach (var line in lines)
        {
            html.Append("<tr>");
            if (kind == "pick") html.Append("<td>").Append(E(line.Bin)).Append("</td>");
            html.Append("<td>").Append(E(line.Name)).Append("<br>").Append(E(line.Item)).Append(" · lot ").Append(E(line.LotId))
                .Append(line.VariantDetails.Length == 0 ? "" : "<br>" + E(line.VariantDetails))
                .Append("</td><td>").Append(line.Color?.ToString(System.Globalization.CultureInfo.InvariantCulture) ?? "—").Append("</td><td>").Append(E(line.Condition))
                .Append("</td><td>").Append(line.Quantity).Append("</td></tr>");
        }
        html.Append("</tbody></table><footer>BrickVault · document ").Append(document).Append("</footer></main></html>");
        return Encoding.UTF8.GetBytes(html.ToString());
    }
}
