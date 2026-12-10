using System.Globalization;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed record FulfillmentDispatchRow(Guid Id,Guid HandoffId,Guid ParcelId,string Kind,string State,int Version,
    string Reason,string TrackingNumber,string? ObservedTracking,string? ObservedStatus,string Notice,string ReviewBasis,
    bool CanApproveCurrent,bool CanRetry,string ExpectedTracking,bool? ObservedDriveThru);
internal sealed record FulfillmentDispatchCommand(Guid CommandId,string OrderId,Guid StepId,int ExpectedVersion,string Action,string Reason,string ExpectedBasis);
internal sealed record FulfillmentDispatchEvent(Guid StepId,int Version,string State,string Reason,string? ObservedTracking,
    string? ObservedStatus,int? HttpStatus,string Notice,string? OperatorReason,DateTime RecordedAt,
    Guid? ApprovalCommandId,int? ApprovedOrderRevision,string? ApprovedBasis,string? ApprovedBy,bool? ObservedDriveThru,int? EvidenceOrderRevision,string? EvidenceBasis);
internal sealed record FulfillmentDispatchPage(IReadOnlyList<FulfillmentDispatchRow> Steps,IReadOnlyList<FulfillmentDispatchEvent> Events);
internal sealed partial class Publication
{
    private sealed record DeliveryStep(Guid Id,long Order,string Kind,string State,int Version,string Reason,Guid? Store,
        string? Generation,string Tracking,bool Current,bool Complete,string LocalStatus,bool TrackingReady,string? WitnessedTracking,
        int OrderRevision,string ReviewBasis,bool Eligible,int ProviderRevision,bool TrackingEligible,
        string ExpectedTracking,string Predecessor,bool PriorConfirmed,bool StatusConfirmed,bool? WitnessedNotice,bool NoticeSeenSent)
    {
        public bool AllowedStatus => LocalStatus is "PAID" or "PACKED" || Kind=="drive-thru" && LocalStatus=="SHIPPED";
        public bool Ready => Kind=="tracking" ? PriorConfirmed : Complete && TrackingReady && (Kind=="status" || StatusConfirmed);
        public bool CanApproveCurrent => State=="review" && !Current && Eligible && AllowedStatus && Ready &&
            Reason is "order_requires_review" or "drained_without_requested_value" &&
            (Kind=="tracking" ? TrackingEligible && WitnessedTracking==Predecessor :
                Kind=="status" || !NoticeSeenSent && WitnessedNotice==false && WitnessedTracking==ExpectedTracking);
        public bool CanRetry => Current && Ready && (Kind=="drive-thru"
            ? State=="review" && Reason=="drained_without_requested_value" && !NoticeSeenSent && WitnessedNotice==false
            : State=="rejected" || State=="review" && Reason is "drained_without_requested_value" or "restored_authority");
    }
    private sealed record RemoteOrder(string Status,string Tracking,bool? SentDriveThru);
    private const string DeliveryColumns="""
        s.id,t.order_id,s.kind,s.state,s.version,s.reason,coalesce(s.store_id,order_status.store_id),s.generation,t.tracking_number,
            t.eligible AND (s.kind<>'tracking' OR t.tracking_eligible) AND
            (EXISTS(SELECT FROM brickvault.fulfillment_dispatch_approvals a
                JOIN brickvault.fulfillment_dispatch_steps approved ON approved.id=a.step_id
                WHERE (approved.id=s.id OR (s.kind='drive-thru' AND approved.kind='status' AND approved.handoff_id=s.handoff_id))
                    AND a.order_id=t.order_id AND a.order_revision=t.revision AND a.manifest_basis=t.basis)
                OR CASE WHEN s.kind='tracking' THEN t.current_basis ELSE t.all_documents_current END
                OR (s.kind='drive-thru' AND t.witnessed_shipment_store=order_status.store_id) IS TRUE),
            t.order_complete,t.local_status,t.all_confirmed,last_read.observed_tracking,t.revision,t.basis,t.eligible,t.provider_revision,t.tracking_eligible,
            CASE WHEN s.kind='tracking' THEN t.prefix ELSE t.full_tracking END,t.predecessor,t.prior_confirmed,t.status_confirmed,last_read.observed_drive_thru,t.notice_seen_sent
        """;
    private const string DeliveryFrom="""
        FROM brickvault.fulfillment_dispatch_steps s JOIN brickvault.fulfillment_dispatch_targets t ON t.handoff_id=s.handoff_id
        LEFT JOIN brickvault.fulfillment_dispatch_steps order_status ON s.kind='drive-thru'
            AND order_status.handoff_id=s.handoff_id AND order_status.kind='status'
        LEFT JOIN LATERAL (SELECT e.observed_tracking,e.observed_status,e.observed_drive_thru FROM brickvault.fulfillment_dispatch_events e
            WHERE e.step_id=s.id AND e.observed_status IS NOT NULL ORDER BY version DESC LIMIT 1) last_read ON true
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
                    AND (s.state<>'pending' OR CASE WHEN s.kind='tracking' THEN t.prior_confirmed
                        ELSE t.order_complete AND t.all_confirmed AND (s.kind='status' OR t.status_confirmed) END)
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
            else if(read.StatusCode==200 && read.Failure is null or "invalid-response")
                await Record(c,step,"review","remote_order_unreadable",store,null,read.StatusCode,null,ct);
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
        bool tracking=step.Kind=="tracking", notice=step.Kind=="drive-thru";
        if(!step.Ready || !tracking && remote.Tracking!=step.ExpectedTracking)
        {await Record(c,step,"review","tracking_or_custody_unconfirmed",store,remote,read.StatusCode,null,ct);return;}
        if(notice && (remote.Status!="SHIPPED" || remote.SentDriveThru is null))
        {await Record(c,step,"review",remote.Status!="SHIPPED"?"shipment_status_changed":"drive_thru_flag_unknown",store,remote,read.StatusCode,null,ct);return;}
        if(notice && remote.SentDriveThru==false && step.NoticeSeenSent)
        {await Record(c,step,"review","drive_thru_evidence_conflict",store,remote,read.StatusCode,null,ct);return;}
        bool matches=step.Kind switch {
            "tracking"=>remote.Tracking==step.ExpectedTracking || await LaterManifestAlreadyPresent(c,step,remote.Tracking,ct),
            "status"=>remote.Status=="SHIPPED",
            _=>remote.SentDriveThru==true
        };
        if(matches)
        {
            var attributable=step.State=="verify" && step.Reason=="write_acknowledged";
            await Record(c,step,"confirmed",attributable?"confirmed_by_readback":"observed_converged",store,remote,read.StatusCode,null,ct);
            return;
        }
        if(tracking && remote.Tracking!=step.Predecessor)
        {await Record(c,step,"review","tracking_changed",store,remote,read.StatusCode,null,ct);return;}
        if(step.State is "sending" or "verify")
        {
            // A drain and identical reads on the same commissioned store qualify a separate operator decision.
            StoreCheckpoint before,after;
            try
            {
                before=await ReadStoreCheckpoint(client,ct,store);
                var second=await client.Send(HttpMethod.Get,path,null,MarketplaceCallKind.Confirmation,ct,store);
                var next=ReadRemote(second,step.Order);
                after=await ReadStoreCheckpoint(client,ct,store);
                if(before!=after || next!=remote || OrderToken(second.Bytes!)!=preflight.Token){await Delay(c,step,ct);return;}
            }
            catch(Exception ex) when(ex is StartupFault or JsonException or KeyNotFoundException or InvalidOperationException)
            {await Delay(c,step,ct);return;}
            await Record(c,step,"review","drained_without_requested_value",store,remote,read.StatusCode,null,ct);
            return;
        }
        if(step.Generation!=RestoreGeneration || !step.Current || !step.AllowedStatus ||
            !notice && remote.Status is not ("PAID" or "PACKED"))
        {await Record(c,step,"review",step.Generation!=RestoreGeneration?"restored_authority":"order_requires_review",store,remote,read.StatusCode,null,ct);return;}
        // A collector timestamps its request before reading the remote state. Keep the
        // status send and its durable outcome on the same side of that boundary.
        bool statusWrite=step.Kind=="status";
        if(statusWrite)
        {
            await using var gate=Query(c,null,"SELECT pg_try_advisory_lock(471139,65)");
            if(await gate.ExecuteScalarAsync(ct) is not true)return;
        }
        try
        {
            await SendDelivery(c,step,remote,path,preflight.Token,port,store,ct);
        }
        finally
        {
            if(statusWrite)
            {
                await using var release=Query(c,null,"SELECT pg_advisory_unlock(471139,65)");
                await release.ExecuteNonQueryAsync(CancellationToken.None);
            }
        }
    }

    private async Task SendDelivery(NpgsqlConnection c,DeliveryStep step,RemoteOrder remote,string path,string orderToken,
        int port,Guid store,CancellationToken ct)
    {
        bool tracking=step.Kind=="tracking",notice=step.Kind=="drive-thru";
        if(!TargetIsEnabled(port,out var currentStore) || currentStore!=store) return;
        if(!await ClaimDelivery(c,step,store,remote,ct)) return;
        // Finish an admitted status attempt and its journal even on graceful worker shutdown.
        // The HTTP timeout still bounds the call while this connection owns collector admission.
        if(step.Kind=="status")ct=CancellationToken.None;
        var claimed=step with {Version=step.Version+1,State="sending"};
        // A null HttpContent permits HttpClient to replay a POST after an empty response.
        // An explicitly zero-length payload preserves the bodyless wire shape and a single attempt.
        var body=notice ? Array.Empty<byte>() : tracking ? JsonSerializer.SerializeToUtf8Bytes(new{shipping=new{tracking_no=step.ExpectedTracking}}) :
            JsonSerializer.SerializeToUtf8Bytes(new{field="status",value="SHIPPED"});
        using var writer = new SimulatedStoreClient(port,new MarketplaceAdmission(db));
        var sent=await writer.Send(notice?HttpMethod.Post:HttpMethod.Put,tracking?path:path+(notice?"/drive_thru":"/status"),body,MarketplaceCallKind.Background,ct,store,orderToken);
        if(!sent.Sent)
        {await Record(c,claimed,"pending","write_not_admitted",store,remote,null,null,ct,15);return;}
        int? code=MetaCode(sent.Bytes);
        if(sent.StatusCode is 400 or 401 or 403 or 404 or 409 or 412 or 422 && code==sent.StatusCode)
        {await Record(c,claimed,"rejected","provider_rejected",store,remote,sent.StatusCode,null,ct);return;}
        var acknowledged=sent.Failure is null && sent.StatusCode==200 && code==200 && ValidAcknowledgment(sent,step);
        // Only an established connection that ended before its response can corroborate
        // a lost status acknowledgment at intake. A connect failure cannot.
        var reason=acknowledged ? "write_acknowledged" :
            step.Kind=="status" && !sent.ResponseEnded ? "status_attempt_unverified" : "write_outcome_unknown";
        await Record(c,claimed,"verify",reason,store,null,sent.StatusCode,null,ct);
    }

    private static bool ValidAcknowledgment(MarketplaceHttpResult sent,DeliveryStep step)
    {
        if(step.Kind=="tracking")return ReadRemote(sent,step.Order)?.Tracking==step.ExpectedTracking;
        try
        {
            using var doc=JsonDocument.Parse(sent.Bytes!,new JsonDocumentOptions{AllowDuplicateProperties=false});
            if(!doc.RootElement.TryGetProperty("data",out var data))return step.Kind=="drive-thru";
            return data.ValueKind==JsonValueKind.Null || data.ValueKind==JsonValueKind.Object && !data.EnumerateObject().Any();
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
            // Existing orders may explicitly report an unassigned tracking number as JSON null.
            // A missing field or a non-string value gives us no safe predecessor to write over.
            var number=row.GetProperty("shipping").GetProperty("tracking_no").GetString()??"";
            bool? notice=row.TryGetProperty("sent_drive_thru",out var sent) && sent.ValueKind is JsonValueKind.True or JsonValueKind.False
                ? sent.GetBoolean() : null;
            return id==order.ToString(CultureInfo.InvariantCulture) && status is {Length:>0 and <=40} ?
                new(status,number,notice):null;
        }
        catch(Exception e) when(e is JsonException or KeyNotFoundException or InvalidOperationException){return null;}
    }
    private static DeliveryStep MapDelivery(NpgsqlDataReader r)=>new(r.GetGuid(0),r.GetInt64(1),r.GetString(2),r.GetString(3),r.GetInt32(4),
        r.GetString(5),Optional<Guid>(r,6),r.IsDBNull(7)?null:r.GetString(7),r.GetString(8),r.GetBoolean(9),r.GetBoolean(10),
        r.GetString(11),r.GetBoolean(12),r.IsDBNull(13)?null:r.GetString(13),r.GetInt32(14),r.GetString(15),r.GetBoolean(16),r.GetInt32(17),r.GetBoolean(18),
        r.GetString(19),r.GetString(20),r.GetBoolean(21),r.GetBoolean(22),Optional<bool>(r,23),r.GetBoolean(24));
    private static async Task<bool> LaterManifestAlreadyPresent(NpgsqlConnection c,DeliveryStep step,string remote,CancellationToken ct)
    {
        // A concurrent later handoff may already be reflected remotely. Only a complete known
        // prefix can satisfy this parcel; never shorten a tracking field that contains it.
        if(!remote.StartsWith(step.ExpectedTracking+", ",StringComparison.Ordinal))return false;
        await using var get=Query(c,null,"SELECT EXISTS(SELECT FROM brickvault.fulfillment_dispatch_targets WHERE order_id=$1 AND prefix=$2)",step.Order,remote);
        return await get.ExecuteScalarAsync(ct) is true;
    }
    private static async Task Delay(NpgsqlConnection c,DeliveryStep s,CancellationToken ct)
    {
        await using var query=Query(c,null,"UPDATE brickvault.fulfillment_dispatch_steps SET next_check=clock_timestamp()+interval '15 seconds' WHERE id=$1 AND version=$2",s.Id,s.Version);
        await query.ExecuteNonQueryAsync(ct);
    }
}
