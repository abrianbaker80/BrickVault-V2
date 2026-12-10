using System.Text;
using System.Text.Json;
using Xunit;

namespace BrickVault.Api.Tests;

public sealed class SimulatedOrderRevisionTests
{
    private const long OrderId = 9_007_199_254_740_993;
    private const string LotA = """
        {"inventory_id":9007199254740995,"item":{"no":"LAB-TRAIN","type":"SET"},"color_id":0,"quantity":2,
         "new_or_used":"U","completeness":"C","description":"Box included","currency_code":"USD","unit_price":"1.2300",
         "remarks":"Private warehouse note"}
        """;
    private const string LotB = """
        {"inventory_id":9007199254740994,"item":{"no":"LAB-TRAIN","type":"SET"},"color_id":0,"quantity":3,
         "new_or_used":"U","completeness":"B","description":"Missing box","currency_code":"USD","unit_price":null}
        """;

    [Theory]
    [InlineData("grand_total")]
    [InlineData("grandtotal")]
    public void PreservesExactAmountsDistinctLotsAndOriginalBatchPositions(string grandTotal)
    {
        var header = SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(2, 2, 5, 2, grandTotal), OrderId);
        var read = ReadItems(header, $"[[{LotA}],[{LotB}]]");
        var snapshot = Assert.IsType<OrderSnapshot>(read.Snapshot);
        Assert.Equal("2026-12-01T12:01:02.000Z", snapshot.Header.DateOrdered);
        Assert.Equal("3.0000", snapshot.Header.Cost.GrandTotal);
        Assert.Null(snapshot.Header.Cost.Subtotal);
        Assert.Equal(2, snapshot.BatchCount);
        Assert.Equal("9007199254740994", snapshot.Lines[0].InventoryId);
        Assert.Equal((2, 1, 0, "USD", null), (snapshot.Lines[0].Batch, snapshot.Lines[0].Line,
            snapshot.Lines[0].ColorId, snapshot.Lines[0].CurrencyCode, snapshot.Lines[0].UnitPrice));
        Assert.Equal((1, 1, "1.2300"), (snapshot.Lines[1].Batch, snapshot.Lines[1].Line, snapshot.Lines[1].UnitPrice));
        var evidence = JsonSerializer.Serialize(new OrderRevisionEvidence(snapshot.Header.DateOrdered, snapshot.Header.Cost, snapshot.Lines), Wire.Json);
        Assert.DoesNotContain("Private", evidence);
        Assert.Equal(snapshot.Lines, JsonSerializer.Deserialize<OrderRevisionEvidence>(evidence, Wire.Json)!.Lines);
    }

    [Fact]
    public void CapturesOnlyFulfillmentShippingAndPaymentTerms()
    {
        var bytes = Envelope(1, 0, """
          {"order_id":9007199254740993,"status":"PAID","total_count":0,"unique_count":0,
           "buyer_name":"Private username","buyer_email":"private@example.invalid",
           "shipping":{"method":"Training parcel","address":{"name":{"full":"Training Recipient"},"full":"1 Fictional Road\nSample Town","country_code":"US"}},
           "payment":{"method":"Training payment","currency_code":"USD","status":"Received","date_paid":"2026-01-05T12:05:00Z","transaction_id":"Private reference"}}
          """);
        var terms = SimulatedOrderDetailClient.DecodeHeader(bytes, OrderId).Header.Terms!;
        Assert.True(terms.Address.Usable());
        Assert.Equal("1 Fictional Road\nSample Town", terms.Address.Full);
        Assert.Equal("Training parcel", terms.ShippingMethod);
        Assert.Equal("Received", terms.PaymentStatus);
        Assert.DoesNotContain("Private", JsonSerializer.Serialize(terms, Wire.Json));
        var missing = SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(1,0,0,0),OrderId).Header.Terms!;
        Assert.False(missing.Address.Usable());
        Assert.Null(missing.PaymentStatus);
        var malformed = Encoding.UTF8.GetString(bytes).Replace("2026-01-05T12:05:00Z","unknown");
        Assert.Throws<OrderPayloadFault>(() => SimulatedOrderDetailClient.DecodeHeader(Encoding.UTF8.GetBytes(malformed), OrderId));
    }

    [Fact]
    public void ComparesReorderingIndependentlyOfMembershipAndAmountFormatting()
    {
        var current = Revision(Candidate(2, 2, $"[[{LotA}],[{LotB}]]"));
        var reordered = Candidate(3, 2, $"[[{LotB}],[{LotA.Replace("1.2300", "1.23")}]]");
        var grouped = Candidate(4, 1, $"[[{LotA},{LotB}]]");
        Assert.Equal("unchanged", OrderRevisions.Decide(Valid(reordered), current, 2, 2).Status);
        Assert.Equal("accepted", OrderRevisions.Decide(Valid(grouped), current, 3, 3).Status);
        Assert.Equal(("review", "revision-conflict", "coherence"), OrderRevisions.Decide(Valid(grouped with { SimulatorRevision = 3 }), current, 3, 3));
        var groupedRevision = Revision(grouped);
        var reversedLines = Candidate(5, 1, $"[[{LotB},{LotA}]]");
        Assert.Equal("unchanged", OrderRevisions.Decide(Valid(reversedLines), groupedRevision, 4, 4).Status);
    }

    [Fact]
    public void HoldsHighWaterAcrossIdenticalReadsAndAcceptsARealReversal()
    {
        var original = Candidate(1, 2, $"[[{LotA}],[{LotB}]]");
        var identicalAtFour = original with { SimulatorRevision = 4 };
        var accepted = Revision(original);
        Assert.Equal("unchanged", OrderRevisions.Decide(Valid(identicalAtFour), accepted, 1, 1).Status);

        var changed = Candidate(3, 2, $"[[{LotA.Replace("Box included", "Manual included")}],[{LotB}]]");
        Assert.Equal(("stale", "older-revision", "coherence"), OrderRevisions.Decide(Valid(changed), accepted, 4, 4));
        Assert.Equal("review", OrderRevisions.Decide(Valid(changed with { SimulatorRevision = 4 }), accepted, 4, 4).Status);
        changed = changed with { SimulatorRevision = 5 };
        Assert.Equal("accepted", OrderRevisions.Decide(Valid(changed), accepted, 4, 4).Status);
        Assert.Equal("accepted", OrderRevisions.Decide(Valid(original with { SimulatorRevision = 6 }), Revision(changed), 5, 5).Status);
    }

    [Fact]
    public void AmendmentsToWitnessedOrdersRequireMatchingStoreAndSnapshotOnBothResources()
    {
        var store=Guid.NewGuid();
        var token=new string('a',64);
        static byte[] Stamp(byte[] document,Guid id,string marker)
        {
            var json=System.Text.Json.Nodes.JsonNode.Parse(document)!;
            json["meta"]!["simulator_id"]=id.ToString();
            json["meta"]!["simulator_order_token"]=marker;
            return Encoding.UTF8.GetBytes(json.ToJsonString());
        }
        var unverified=Assert.Throws<OrderPayloadFault>(()=>SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(99,2,5,2),OrderId,store));
        Assert.Equal("shipment-store-unverified",unverified.Reason);
        Assert.Null(unverified.ObservedRevision);
        var header=SimulatedOrderDetailClient.DecodeHeader(Stamp(HeaderBytes(3,2,5,2),store,token),OrderId,store);
        var items=Envelope(3,2,$"[[{LotA}],[{LotB}]]");
        Assert.Equal("PAID",header.Header.Status);
        Assert.NotNull(SimulatedOrderDetailClient.DecodeItems(Stamp(items,store,token),OrderId,header,store).Snapshot);
        foreach(var invalid in new[]{items,Stamp(items,Guid.NewGuid(),token),Stamp(items,store,new string('b',64))})
        {
            var result=SimulatedOrderDetailClient.DecodeItems(invalid,OrderId,header,store);
            Assert.Null(result.Snapshot);
            Assert.Equal(("coherence","shipment-store-unverified"),(result.Stage,result.Reason));
        }
        Assert.NotNull(SimulatedOrderDetailClient.DecodeItems(items,OrderId,header).Snapshot);
    }

    [Fact]
    public void IncompleteReadFencesOlderSnapshotEvenWithoutAnAcceptedRevision()
    {
        var failedAtFour = new OrderReadResult(null, "items", "http-error", 4);
        var current = Candidate(2, 2, $"[[{LotA}],[{LotB}]]");
        Assert.Equal(("review", "http-error", "items"), OrderRevisions.Decide(failedAtFour, null, 5, null));
        Assert.Equal(("stale", "older-revision", "coherence"), OrderRevisions.Decide(Valid(current), null, failedAtFour.SimulatorRevision, null));
        Assert.Equal("accepted", OrderRevisions.Decide(Valid(current with { SimulatorRevision = 4 }), null, failedAtFour.SimulatorRevision, null).Status);
    }

    [Fact]
    public void CrossingMarkersFenceOlderCoherentReadsAndPreserveBothTrustedObservations()
    {
        var header = SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(6, 2, 5, 2), OrderId);
        var crossed = SimulatedOrderDetailClient.DecodeItems(Envelope(8, 2, $"[[{LotA}],[{LotB}]]"), OrderId, header);
        Assert.Equal(("incoherent-revision", 6, 8, 8), (crossed.Reason, crossed.HeaderSimulatorRevision, crossed.ItemsSimulatorRevision, crossed.SimulatorRevision));

        var accepted = Revision(Candidate(5, 2, $"[[{LotA}],[{LotB}]]"));
        var change = Candidate(7, 2, $"[[{LotA.Replace("Box included", "Manual included")}],[{LotB}]]");
        Assert.Equal("stale", OrderRevisions.Decide(Valid(change), accepted, crossed.SimulatorRevision, 5).Status);
        Assert.Equal("accepted", OrderRevisions.Decide(Valid(change with { SimulatorRevision = 8 }), accepted, crossed.SimulatorRevision, 5).Status);
        Assert.Equal("review", OrderRevisions.Decide(Valid(change with { SimulatorRevision = 8 }), accepted, crossed.SimulatorRevision, 8).Status);

        var wrong = SimulatedOrderDetailClient.DecodeItems(Envelope(12, 2, $"[[{LotA}],[{LotB}]]", 71001), OrderId, header);
        Assert.Equal(("mismatched-order", 6, (int?)null, 6), (wrong.Reason, wrong.HeaderSimulatorRevision, wrong.ItemsSimulatorRevision, wrong.SimulatorRevision));
        var wrongRow = SimulatedOrderDetailClient.DecodeItems(Envelope(12, 2, $"[[],[{LotB.Insert(1, "\"order_id\":71001,")}]]"), OrderId, header);
        Assert.Equal(("mismatched-order", (int?)null, 6), (wrongRow.Reason, wrongRow.ItemsSimulatorRevision, wrongRow.SimulatorRevision));
    }

    [Theory]
    [InlineData("\\uD800")]
    [InlineData("\\uDC00")]
    public void InvalidEscapedSurrogatesInHeaderAndLineProduceReview(string surrogate)
    {
        var headerBytes = HeaderBytes(6, 2, 5, 2);
        var malformed = Encoding.UTF8.GetString(headerBytes).Replace("PAID", surrogate);
        var headerFault = Assert.Throws<OrderPayloadFault>(() => SimulatedOrderDetailClient.DecodeHeader(Encoding.UTF8.GetBytes(malformed), OrderId));
        Assert.Equal(("invalid-response", 6), (headerFault.Reason, headerFault.ObservedRevision));

        var header = SimulatedOrderDetailClient.DecodeHeader(headerBytes, OrderId);
        var items = ReadItems(header, $"[[{LotA.Replace("Box included", surrogate)}],[{LotB}]]");
        Assert.Equal(("review", "invalid-response", "items"), OrderRevisions.Decide(items, null, null, null));
        Assert.Equal((6, 6), (items.HeaderSimulatorRevision, items.ItemsSimulatorRevision));
    }

    [Fact]
    public void MalformedPropertyNamesProduceReviewDuringDocumentParsing()
    {
        var original = HeaderBytes(2, 2, 5, 2);
        var badHeader = Encoding.UTF8.GetString(original).Replace("buyer_name", "\\uD800");
        var fault = Assert.Throws<OrderPayloadFault>(() => SimulatedOrderDetailClient.DecodeHeader(Encoding.UTF8.GetBytes(badHeader), OrderId));
        Assert.Equal("invalid-response", fault.Reason);

        var header = SimulatedOrderDetailClient.DecodeHeader(original, OrderId);
        var badLot = LotA.Replace("description", "\\uD800");
        var result = ReadItems(header, $"[[{badLot}],[{LotB}]]");
        Assert.Equal(("items", "invalid-response"), (result.Stage, result.Reason));
        Assert.Null(result.Snapshot);
    }

    [Fact]
    public void MissingOrIncoherentEvidenceCannotBecomeAnAcceptedEmptyOrder()
    {
        var header = SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(2, 2, 5, 2), OrderId);
        Assert.Equal("incomplete-batches", ReadItems(header, $"[[{LotA}]]").Reason);
        Assert.Equal("incomplete-batches", ReadItems(header, $"[[{LotA}],[]]").Reason);
        Assert.Equal("count-mismatch", ReadItems(header, $"[[{LotA.Replace("quantity\":2", "quantity\":1")}],[{LotB}]]").Reason);
        Assert.Equal("ambiguous-lot", ReadItems(header, $"[[{LotA}],[{LotA}]]").Reason);
        Assert.Equal("ambiguous-lot", ReadItems(header, $"[[{LotA.Replace("9007199254740995", "null")}],[{LotB}]]").Reason);
        Assert.Equal("invalid-response", ReadItems(header, $"[[{LotA.Replace("\"1.2300\"", "1.23")}],[{LotB}]]").Reason);
        Assert.Equal("incoherent-revision", SimulatedOrderDetailClient.DecodeItems(Envelope(3, 2, $"[[{LotA}],[{LotB}]]"), OrderId, header).Reason);
        Assert.Equal("mismatched-order", SimulatedOrderDetailClient.DecodeItems(Envelope(2, 2, $"[[{LotA}],[{LotB}]]", 71001), OrderId, header).Reason);
        Assert.Equal("mismatched-order", Assert.Throws<OrderPayloadFault>(() =>
            SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(2, 2, 5, 2, actualOrder: 71001), OrderId)).Reason);

        var empty = SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(4, 0, 0, 0), OrderId);
        Assert.Empty(Assert.IsType<OrderSnapshot>(ReadItems(empty, "[]").Snapshot).Lines);
    }

    private static OrderRevision Revision(OrderSnapshot snapshot) => new(1, snapshot.SimulatorRevision, DateTime.UnixEpoch, Guid.Empty,
        snapshot.Header.Status, snapshot.Header.TotalCount, snapshot.Header.UniqueCount, snapshot.BatchCount, snapshot.Header.DateOrdered,
        snapshot.Header.Cost, snapshot.Lines);

    private static OrderReadResult Valid(OrderSnapshot snapshot) => new(snapshot, null, null, snapshot.SimulatorRevision, snapshot.SimulatorRevision);

    private static OrderSnapshot Candidate(int version, int batches, string items) => Assert.IsType<OrderSnapshot>(ReadItems(
        SimulatedOrderDetailClient.DecodeHeader(HeaderBytes(version, batches, 5, 2), OrderId), items).Snapshot);

    private static OrderReadResult ReadItems(OrderHeaderResponse header, string items) => SimulatedOrderDetailClient.DecodeItems(
        Envelope(header.SimulatorRevision, header.BatchCount, items), OrderId, header);

    private static byte[] HeaderBytes(int version, int batches, int quantity, int unique, string grandTotal = "grand_total",
        long actualOrder = OrderId) => Envelope(version, batches, $$"""
        {"order_id":{{actualOrder}},"date_ordered":"2026-12-01T12:01:02.000Z","status":"PAID","total_count":{{quantity}},"unique_count":{{unique}},
         "buyer_name":"Private buyer","cost":{"currency_code":"USD","{{grandTotal}}":"3.0000","subtotal":null} }
        """);

    private static byte[] Envelope(int version, int batches, string data, long metaOrder = OrderId) => Encoding.UTF8.GetBytes($$"""
        {"meta":{"code":200,"simulator_order_id":{{metaOrder}},"simulator_revision":{{version}},"simulator_batch_count":{{batches}}},"data":{{data}}}
        """);
}
