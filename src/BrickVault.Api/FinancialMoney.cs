using System.Globalization;
using System.Numerics;

namespace BrickVault.Api;

internal static class FinancialMoney
{
    internal static decimal Unit(string currency) => OfferPriceScale.Digits(currency) switch
    {
        0 => 1m, 3 => 1000m, 4 => 10000m, _ => 100m
    };

    internal static decimal? Receipt(decimal? minor, string currency) => minor / Unit(currency);

    internal static decimal? Parse(string? amount)
    {
        if (!decimal.TryParse(amount,NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint,
                CultureInfo.InvariantCulture,out var number)) return null;
        var normalized = OrderSnapshot.AmountValue(amount);
        return normalized == number.ToString("0.############################",CultureInfo.InvariantCulture) ? number : null;
    }

    internal static decimal? Extended(decimal? price,int quantity)
    {
        if (price is not { } exact || exact < 0 || quantity <= 0) return null;
        try
        {
            var value=exact*quantity;
            return value/quantity==exact ? value : null;
        }
        catch (OverflowException) { return null; }
    }

    internal static IReadOnlyList<decimal>? Allocate(decimal amount,IEnumerable<decimal> weights,string currency)
    {
        var parts=weights.Select(Parts).ToArray();
        var precision=parts.Max(part=>part.Scale);
        var units=parts.Select(part=>part.Integer*BigInteger.Pow(10,precision-part.Scale)).ToArray();
        var total=units.Aggregate(BigInteger.Zero,(sum,value)=>sum+value);
        var (integer,scale)=Parts(amount);
        var digits=Math.Max(scale,OfferPriceScale.Digits(currency));
        var amountUnits=integer*BigInteger.Pow(10,digits-scale);
        BigInteger crossed=0,assigned=0;
        var shares=new List<decimal>(units.Length);
        foreach (var weight in units)
        {
            crossed+=weight;
            var next=amountUnits*crossed/total;
            var share=next-assigned;
            var text=BigInteger.Abs(share).ToString(CultureInfo.InvariantCulture).PadLeft(digits+1,'0');
            if (digits>0) text=text.Insert(text.Length-digits,".");
            if (Parse(share.Sign<0 ? "-"+text : text) is not { } exact) return null;
            shares.Add(exact);
            assigned=next;
        }
        return shares;
    }

    private static (BigInteger Integer,int Scale) Parts(decimal value)
    {
        var bits=decimal.GetBits(value);
        var integer=((BigInteger)(uint)bits[2]<<64) | ((BigInteger)(uint)bits[1]<<32) | (uint)bits[0];
        var scale=(bits[3]>>16)&255;
        while (scale>0 && integer%10==0) { integer/=10; scale--; }
        return ((bits[3]<0 ? -1 : 1)*integer,scale);
    }

    internal static decimal? Known(IEnumerable<decimal?> values)
    {
        decimal? total = null;
        foreach (var amount in values)
            if (amount.HasValue) total = total.GetValueOrDefault() + amount.Value;
        return total;
    }
}
