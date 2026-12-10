using System.Text;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class ReconciledCsvTests
{
    [Fact]
    public async Task KnownTotalsPreserveSignedDecimalsAndUnknownsWithinCurrency()
    {
        var ct = TestContext.Current.CancellationToken;
        await using var buffer=new MemoryStream();
        await using (var writer=new StreamWriter(buffer, new UTF8Encoding(false), 4096, leaveOpen:true){NewLine="\r\n"})
        {
            var csv=new ReconciledCsv(writer,"offers",new DateTime(2026,6,1,0,0,0,DateTimeKind.Utc),null,null,
                ["source","amount"],["amount"]);
            await csv.Header(ct);
            await csv.Detail("USD",["=formula, \"example\"",9007199254740993.12m],ct);
            await csv.Detail("USD",["'original",-0.05m],ct);
            await csv.Detail("USD",["third",null],ct);
            await csv.Detail("EUR",["zero",0],ct);
            await csv.Detail("JPY",["unknown",null],ct);
            await csv.Finish(ct);
        }
        string output=Encoding.UTF8.GetString(buffer.ToArray());
        Assert.Contains("\"'=formula, \"\"example\"\"\"",output);
        Assert.Contains("\"''original\",\"-0.05\"",output);
        var lines=output.Split("\r\n",StringSplitOptions.RemoveEmptyEntries);
        string Control(string kind,string currency)=>lines.Single(line=>line.StartsWith("\""+kind+"\"",StringComparison.Ordinal)
            && line.Contains("\""+currency+"\"",StringComparison.Ordinal));
        Assert.EndsWith("\"3\",,\"9007199254740993.07\"",Control("known_total","USD"));
        Assert.EndsWith(",,\"1\"",Control("missing_count","USD"));
        Assert.EndsWith("\"1\",,\"0\"",Control("known_total","EUR"));
        Assert.EndsWith("\"1\",,",Control("known_total","JPY"));
    }
}
