using System.Text;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class FinishedFulfillmentTests
{
    [Fact]
    public void MixedPickListMarksSeparateBuildsWithoutChangingOrdinaryLists()
    {
        var document = Guid.NewGuid();
        string Render(bool separate) => Encoding.UTF8.GetString(FulfillmentPrint.Render("pick", "102", 1,
            "Letter", document, null, null, [new ShippingLine("403", "A-12", "A", "Fictional bracket",
                7, "U", 1, Guid.NewGuid(), "")], null, separateFinished: separate));
        var mixed = Render(true);
        Assert.Contains("Finished items are separate.", mixed);
        Assert.Contains("A-12", mixed);
        Assert.DoesNotContain("Finished items are separate.", Render(false));
    }
}
