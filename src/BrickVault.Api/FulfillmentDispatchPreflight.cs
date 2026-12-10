using System.Security.Cryptography;
using System.Text.Json;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication
{
    private sealed record ShippingPreflight(string? Token, bool Changed);

    // Both resources belong to the same commissioned simulator and the same order snapshot.
    // Each tracking, status or notice write presents that token to the simulator at the point of mutation.
    private static async Task<ShippingPreflight> VerifyShippingOrder(NpgsqlConnection c,SimulatedStoreClient client,
        DeliveryStep step,string path,Guid store,MarketplaceHttpResult headerResult,RemoteOrder remote,CancellationToken ct)
    {
        var items = await client.Send(HttpMethod.Get,path+"/items",null,MarketplaceCallKind.Confirmation,ct,store);
        if (items.Failure is not null || items.StatusCode!=200 || items.Bytes is null)
            return new(null,items.StatusCode==200 && items.Failure is null or "invalid-response" or "simulator_identity_unverified");
        try
        {
            var header=SimulatedOrderDetailClient.DecodeHeader(headerResult.Bytes!,step.Order);
            var snapshot=SimulatedOrderDetailClient.DecodeItems(items.Bytes,step.Order,header).Snapshot;
            var token=OrderToken(headerResult.Bytes!);
            if (snapshot?.Header.Terms is null || token is null || token!=OrderToken(items.Bytes)) return new(null,true);
            await using var tx=await c.BeginTransactionAsync(System.Data.IsolationLevel.RepeatableRead,ct);
            var current=await OrderRevisions.Revision(c,tx,step.Order,step.OrderRevision,ct);
            await using var get=Query(c,tx,"""
                SELECT o.terms_digest FROM brickvault.fulfillment_dispatch_targets t
                JOIN brickvault.fulfillment_dispatch_steps s ON s.handoff_id=t.handoff_id
                JOIN brickvault.fulfillment_order_terms o ON o.order_id=t.order_id AND o.revision=t.revision
                WHERE s.id=$1 AND t.revision=$2 AND t.provider_revision=$3
                """,step.Id,step.OrderRevision,step.ProviderRevision);
            if (current is null || await get.ExecuteScalarAsync(ct) is not byte[] expected) return new(null,true);
            // A shipping status written by this workflow may already be visible before the intake collector runs.
            var observed=snapshot with { Header=snapshot.Header with { Status=remote.Status=="SHIPPED"?current.Status:snapshot.Header.Status } };
            var terms=LotOwnershipRules.Digest("fulfillment-header",snapshot.Header.Terms);
            if (header.SimulatorRevision!=step.ProviderRevision || !observed.Matches(current) ||
                !CryptographicOperations.FixedTimeEquals(terms,expected)) return new(null,true);
            return new(token,false);
        }
        catch (Exception ex) when (ex is OrderPayloadFault or JsonException or KeyNotFoundException or InvalidOperationException)
        { return new(null,true); }
    }

    private static string? OrderToken(byte[] bytes)
    {
        using var doc=JsonDocument.Parse(bytes);
        if (!doc.RootElement.GetProperty("meta").TryGetProperty("simulator_order_token",out var field)) return null;
        var value=field.GetString();
        return value is {Length:64} && value.All(char.IsAsciiHexDigitLower)?value:null;
    }
}
