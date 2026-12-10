using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FulfillmentDispatchRow(Guid Id,Guid HandoffId,Guid ParcelId,string Kind,string State,int Version,
    string Reason,string TrackingNumber,string? ObservedTracking,string? ObservedStatus,string Notice,string ReviewBasis,
    bool CanApproveCurrent,bool CanRetry);
internal sealed record FulfillmentDispatchCommand(Guid CommandId,string OrderId,Guid StepId,int ExpectedVersion,string Action,string Reason,string ExpectedBasis);
internal sealed record FulfillmentDispatchEvent(Guid StepId,int Version,string State,string Reason,string? ObservedTracking,
    string? ObservedStatus,int? HttpStatus,string Notice,string? OperatorReason,DateTime RecordedAt,
    Guid? ApprovalCommandId,int? ApprovedOrderRevision,string? ApprovedBasis,string? ApprovedBy);
internal sealed record FulfillmentDispatchPage(IReadOnlyList<FulfillmentDispatchRow> Steps,IReadOnlyList<FulfillmentDispatchEvent> Events);
internal sealed partial class Publication
{
    private sealed record DeliveryStep(Guid Id,long Order,string Kind,string State,int Version,string Reason,Guid? Store,
        string? Generation,string Tracking,bool Current,bool Complete,string LocalStatus,bool TrackingReady,string? WitnessedTracking,
        int OrderRevision,string ReviewBasis,bool Eligible,int ProviderRevision,bool TrackingEligible)
    {
        public bool CanApproveCurrent => State=="review" && !Current && Eligible && LocalStatus is "PAID" or "PACKED" &&
            Reason is "order_requires_review" or "drained_without_requested_value" &&
            (Kind=="tracking" ? TrackingEligible && WitnessedTracking=="" : Complete && TrackingReady);
        public bool CanRetry => Current && (State=="rejected" || State=="review" && Reason is "drained_without_requested_value" or "restored_authority");
    }
    private sealed record RemoteOrder(string Status,string Tracking);
    private const string DeliveryColumns="""
        s.id,t.order_id,s.kind,s.state,s.version,s.reason,s.store_id,s.generation,t.tracking_number,
            t.eligible AND (s.kind<>'tracking' OR t.tracking_eligible) AND (EXISTS(SELECT FROM brickvault.fulfillment_dispatch_approvals a WHERE a.step_id=s.id
                AND a.order_id=t.order_id AND a.order_revision=t.revision AND a.manifest_basis=t.basis)
                OR CASE WHEN s.kind='status' THEN t.all_documents_current ELSE t.current_basis END),
            t.order_complete,t.local_status,NOT EXISTS(SELECT 1 FROM brickvault.fulfillment_dispatch_steps k
                JOIN brickvault.fulfillment_dispatch_targets v ON v.handoff_id=k.handoff_id
                WHERE v.order_id=t.order_id AND k.kind='tracking' AND k.state NOT IN ('confirmed','retained')),
            (SELECT e.observed_tracking FROM brickvault.fulfillment_dispatch_events e WHERE e.step_id=s.id
                AND e.observed_tracking IS NOT NULL ORDER BY version DESC LIMIT 1),t.revision,t.basis,t.eligible,t.provider_revision,t.tracking_eligible
        """;
    private const string DeliveryFrom="""
        FROM brickvault.fulfillment_dispatch_steps s JOIN brickvault.fulfillment_dispatch_targets t ON t.handoff_id=s.handoff_id
        """;
    private const string DeliverySelect="SELECT "+DeliveryColumns+" "+DeliveryFrom;

    internal async Task<PublicationWork> DispatchShipment(int port,CancellationToken ct)
    {
        if(!TargetIsEnabled(port,out var store)) return new(null,"disabled",5);
        await using var c=await db.OpenConnectionAsync(ct);
        await using var lease=Query(c,null,"SELECT pg_try_advisory_lock(471139,69)");
        if(await lease.ExecuteScalarAsync(ct) is not true) return new(null,"busy",2);
        try
        {
            var rows=await Rows(c,null,DeliverySelect+"""
                 WHERE s.state IN ('pending','verify','sending') AND s.next_check<=clock_timestamp()
                    AND (s.kind='tracking' OR s.state<>'pending' OR (t.order_complete AND NOT EXISTS(
                        SELECT 1 FROM brickvault.fulfillment_dispatch_steps k JOIN brickvault.fulfillment_dispatch_targets v
                        ON v.handoff_id=k.handoff_id WHERE v.order_id=t.order_id AND k.kind='tracking' AND k.state NOT IN ('confirmed','retained'))))
                 ORDER BY s.next_check,s.id LIMIT 1
                """,MapDelivery,ct);
            var step=rows.SingleOrDefault();
            if(step is null) return new(null,"idle",3);
            using var client=new SimulatedStoreClient(port,new MarketplaceAdmission(db));
            await ProcessDelivery(c,client,step,port,store,ct);
            return new(step.Id,"checked",1);
        }
        finally
        {
            await using var release=Query(c,null,"SELECT pg_advisory_unlock(471139,69)");
            await release.ExecuteNonQueryAsync(CancellationToken.None);
        }
    }

    private async Task ProcessDelivery(NpgsqlConnection c,SimulatedStoreClient client,DeliveryStep step,int port,Guid store,CancellationToken ct)
    {
        if(step.Store is not null && step.Store!=store)
        {await Record(c,step,"review","different_store",step.Store,null,null,null,ct);return;}
        var path="orders/"+step.Order.ToString(CultureInfo.InvariantCulture);
        var read=await client.Send(HttpMethod.Get,path,null,MarketplaceCallKind.Confirmation,ct,store);
        var remote=ReadRemote(read,step.Order);
        if(remote is null)
        {
            if(read.Failure=="simulator_identity_unverified")
                await Record(c,step,"review","different_store",store,null,read.StatusCode,null,ct);
            else await Delay(c,step,ct);
            return;
        }
        var preflight = await VerifyShippingOrder(c,client,step,path,store,read,remote,ct);
        if (preflight.Token is null)
        {
            if (preflight.Changed) await Record(c,step,"review","remote_order_changed",store,remote,read.StatusCode,null,ct);
            else await Delay(c,step,ct);
            return;
        }
        bool tracking=step.Kind=="tracking";
        bool matches=tracking?remote.Tracking==step.Tracking:remote.Status=="SHIPPED";
        if(matches)
        {
            var attributable=step.State=="verify" && step.Reason=="write_acknowledged";
            await Record(c,step,"confirmed",attributable?"confirmed_by_readback":"observed_converged",store,remote,read.StatusCode,null,ct);
            return;
        }
        if(step.Reason=="verify_retained_tracking")
        {
            var known=remote.Tracking.Length>0 && remote.Tracking==step.WitnessedTracking &&
                await KnownTracking(c,step.Order,remote.Tracking,ct);
            await Record(c,step,known?"retained":"review",known?"retained_verified_parcel_tracking":"tracking_changed",store,remote,read.StatusCode,null,ct);
            return;
        }
        if(tracking && remote.Tracking.Length!=0)
        {await Record(c,step,"review","existing_order_tracking",store,remote,read.StatusCode,null,ct);return;}
        if(step.State is "sending" or "verify")
        {
            // A drain and identical reads on the same commissioned store qualify a separate operator decision.
            StoreCheckpoint before,after;
            try
            {
                before=await ReadStoreCheckpoint(client,ct,store);
                var next=ReadRemote(await client.Send(HttpMethod.Get,path,null,MarketplaceCallKind.Confirmation,ct,store),step.Order);
                after=await ReadStoreCheckpoint(client,ct,store);
                if(before!=after || next!=remote){await Delay(c,step,ct);return;}
            }
            catch(Exception ex) when(ex is StartupFault or JsonException or KeyNotFoundException or InvalidOperationException)
            {await Delay(c,step,ct);return;}
            await Record(c,step,"review","drained_without_requested_value",store,remote,read.StatusCode,null,ct);
            return;
        }
        if(step.Generation!=RestoreGeneration || !step.Current || step.LocalStatus is not ("PAID" or "PACKED") ||
            remote.Status is not ("PAID" or "PACKED"))
        {await Record(c,step,"review",step.Generation!=RestoreGeneration?"restored_authority":"order_requires_review",store,remote,read.StatusCode,null,ct);return;}
        if(!tracking && (!step.TrackingReady || !step.Complete || !await KnownTracking(c,step.Order,remote.Tracking,ct)))
        {await Record(c,step,"review","tracking_or_custody_unconfirmed",store,remote,read.StatusCode,null,ct);return;}
        if(!TargetIsEnabled(port,out var currentStore) || currentStore!=store) return;
        if(!await ClaimDelivery(c,step,store,remote,ct)) return;
        var claimed=step with {Version=step.Version+1,State="sending"};
        var body=tracking?JsonSerializer.SerializeToUtf8Bytes(new{shipping=new{tracking_no=step.Tracking}}):
            JsonSerializer.SerializeToUtf8Bytes(new{field="status",value="SHIPPED"});
        using var writer = new SimulatedStoreClient(port,new MarketplaceAdmission(db));
        var sent=await writer.Send(HttpMethod.Put,tracking?path:path+"/status",body,MarketplaceCallKind.Background,ct,store,preflight.Token);
        if(!sent.Sent)
        {await Record(c,claimed,"pending","write_not_admitted",store,remote,null,null,ct,15);return;}
        int? code=MetaCode(sent.Bytes);
        if(sent.StatusCode is 400 or 401 or 403 or 404 or 409 or 412 or 422 && code==sent.StatusCode)
        {await Record(c,claimed,"rejected","provider_rejected",store,remote,sent.StatusCode,null,ct);return;}
        var acknowledged=sent.Failure is null && sent.StatusCode==200 && code==200 && ValidAcknowledgment(sent,step);
        await Record(c,claimed,"verify",acknowledged?"write_acknowledged":"write_outcome_unknown",store,null,sent.StatusCode,null,ct);
    }

    private static bool ValidAcknowledgment(MarketplaceHttpResult sent,DeliveryStep step)
    {
        if(step.Kind=="tracking")return ReadRemote(sent,step.Order)?.Tracking==step.Tracking;
        try
        {
            using var doc=JsonDocument.Parse(sent.Bytes!,new JsonDocumentOptions{AllowDuplicateProperties=false});
            return doc.RootElement.TryGetProperty("data",out var data) &&
                (data.ValueKind==JsonValueKind.Null || data.ValueKind==JsonValueKind.Object && !data.EnumerateObject().Any());
        }
        catch(JsonException){return false;}
    }

    private static int? MetaCode(byte[]? bytes)
    {
        if(bytes is null)return null;
        try
        {
            using var doc=JsonDocument.Parse(bytes,new JsonDocumentOptions{AllowDuplicateProperties=false,MaxDepth=24});
            return doc.RootElement.GetProperty("meta").GetProperty("code").GetInt32();
        }
        catch(Exception e) when(e is JsonException or KeyNotFoundException or InvalidOperationException or FormatException){return null;}
    }
    private static RemoteOrder? ReadRemote(MarketplaceHttpResult result,long order)
    {
        if(result.Failure is not null || result.StatusCode!=200 || MetaCode(result.Bytes)!=200)return null;
        try
        {
            using var doc=JsonDocument.Parse(result.Bytes!,new JsonDocumentOptions{AllowDuplicateProperties=false,MaxDepth=24});
            var row=doc.RootElement.GetProperty("data");
            var id=row.GetProperty("order_id").ToString();
            var status=row.GetProperty("status").GetString();
            var number=row.GetProperty("shipping").GetProperty("tracking_no").GetString()??"";
            return id==order.ToString(CultureInfo.InvariantCulture) && status is {Length:>0 and <=40} && number.Length<=150 ?
                new(status,number):null;
        }
        catch(Exception e) when(e is JsonException or KeyNotFoundException or InvalidOperationException){return null;}
    }
    private static DeliveryStep MapDelivery(NpgsqlDataReader r)=>new(r.GetGuid(0),r.GetInt64(1),r.GetString(2),r.GetString(3),r.GetInt32(4),
        r.GetString(5),Optional<Guid>(r,6),r.IsDBNull(7)?null:r.GetString(7),r.GetString(8),r.GetBoolean(9),r.GetBoolean(10),
        r.GetString(11),r.GetBoolean(12),r.IsDBNull(13)?null:r.GetString(13),r.GetInt32(14),r.GetString(15),r.GetBoolean(16),r.GetInt32(17),r.GetBoolean(18));
    private static async Task<bool> KnownTracking(NpgsqlConnection c,long order,string value,CancellationToken ct)
    {
        await using var get=Query(c,null,"SELECT EXISTS(SELECT 1 FROM brickvault.fulfillment_dispatch_targets WHERE order_id=$1 AND tracking_number=$2)",order,value);
        return await get.ExecuteScalarAsync(ct) is true;
    }
    private static async Task Delay(NpgsqlConnection c,DeliveryStep s,CancellationToken ct)
    {
        await using var query=Query(c,null,"UPDATE brickvault.fulfillment_dispatch_steps SET next_check=clock_timestamp()+interval '15 seconds' WHERE id=$1 AND version=$2",s.Id,s.Version);
        await query.ExecuteNonQueryAsync(ct);
    }
}
