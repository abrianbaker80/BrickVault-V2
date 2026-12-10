using System.Security.Cryptography;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class Publication
{
    private static async Task<bool> ClaimDelivery(NpgsqlConnection c,DeliveryStep step,Guid store,RemoteOrder remote,CancellationToken ct)
    {
        await using var tx=await c.BeginTransactionAsync(ct);
        await using var guard=Query(c,tx,"SELECT pg_advisory_xact_lock(471139,65)");
        await guard.ExecuteNonQueryAsync(ct);
        var now=(await Rows(c,tx,DeliverySelect+" WHERE s.id=$1 FOR UPDATE OF s",MapDelivery,ct,step.Id)).Single();
        if(now!=step || !now.Current || !now.Ready || !now.AllowedStatus)return false;
        if(!await WriteDeliveryEvent(c,tx,step,"sending","wire_claimed",store,remote,null,null,null,ct))return false;
        await tx.CommitAsync(ct);
        return true;
    }
    private static async Task Record(NpgsqlConnection c,DeliveryStep step,string state,string reason,Guid? store,RemoteOrder? remote,
        int? http,Guid? command,CancellationToken ct,int delay=0)
    {
        await using var tx=await c.BeginTransactionAsync(ct);
        if(state=="confirmed" || (step.Kind=="status" && state=="review"))
        {
            // The collector, address reviewer or packer can change the order while its
            // external reads are in flight. A confirmation or status hold belongs to the snapshot it read.
            await using var guard=Query(c,tx,"SELECT pg_advisory_xact_lock(471139,65)");
            await guard.ExecuteNonQueryAsync(ct);
            var current=(await Rows(c,tx,DeliverySelect+" WHERE s.id=$1 FOR UPDATE OF s",MapDelivery,ct,step.Id)).Single();
            if(current!=step)return;
        }
        if(await WriteDeliveryEvent(c,tx,step,state,reason,store,remote,http,command,null,ct,delay))
            await tx.CommitAsync(ct);
    }
    private static async Task<bool> WriteDeliveryEvent(NpgsqlConnection c,NpgsqlTransaction tx,DeliveryStep step,string state,string reason,
        Guid? store,RemoteOrder? remote,int? http,Guid? command,string? operatorReason,CancellationToken ct,int delay=0,bool renew=false)
    {
        var notice=step.Kind!="drive-thru" ? "none" : (state,reason) switch {
            ("confirmed",_)=>"provider_marked_sent",
            (_,"write_acknowledged")=>"provider_accepted",
            (_,"wire_claimed" or "write_outcome_unknown")=>"outcome_unknown",
            _=>"none"
        };
        await using var update=Query(c,tx,"""
            UPDATE brickvault.fulfillment_dispatch_steps SET state=$3,reason=$4,version=version+1,
                store_id=COALESCE(store_id,$5),generation=CASE WHEN $6 THEN $7 ELSE generation END,
                next_check=clock_timestamp()+make_interval(secs=>$8),notice=CASE WHEN $9='none' THEN notice ELSE $9 END
            WHERE id=$1 AND version=$2 RETURNING notice
            """,step.Id,step.Version,state,reason,Nullable(NpgsqlDbType.Uuid,store),renew,Nullable(NpgsqlDbType.Text,RestoreGeneration),
            delay,notice);
        if(await update.ExecuteScalarAsync(ct) is not string persistedNotice)return false;
        const string eventColumns="INSERT INTO brickvault.fulfillment_dispatch_events(step_id,version,state,reason,store_id,observed_tracking,observed_status,http_status,notice,observed_drive_thru,evidence_order_revision,evidence_basis";
        object[] fields=[step.Id,step.Version+1,state,reason,Nullable(NpgsqlDbType.Uuid,store),Nullable(NpgsqlDbType.Text,remote?.Tracking),
            Nullable(NpgsqlDbType.Text,remote?.Status),Nullable(NpgsqlDbType.Integer,http),persistedNotice,Nullable(NpgsqlDbType.Boolean,remote?.SentDriveThru),step.OrderRevision,step.ReviewBasis];
        // Worker credentials cannot supply operator command IDs or reasons.
        await using var append=command is Guid operatorCommand
            ? Query(c,tx,eventColumns+",command_id,operator_reason) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)",[..fields,operatorCommand,operatorReason!])
            : Query(c,tx,eventColumns+") VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",fields);
        await append.ExecuteNonQueryAsync(ct);
        return true;
    }

    internal async Task<FulfillmentDispatchPage> ShipmentJournal(string orderId,CancellationToken ct)
    {
        if(!OrderRevisions.ParseOrderId(orderId,out var id))throw Fault.Invalid();
        await using var c=await db.OpenConnectionAsync(ct);
        await using var tx=await c.BeginTransactionAsync(System.Data.IsolationLevel.RepeatableRead,ct);
        var rows=await Rows(c,tx,"SELECT "+DeliveryColumns+",t.handoff_id,t.parcel_id,last_read.observed_status,s.notice "+DeliveryFrom+" "+"""
            WHERE t.order_id=$1 ORDER BY CASE s.kind WHEN 'tracking' THEN 0 WHEN 'status' THEN 1 ELSE 2 END,t.handoff_sequence
            """,r=>{
                var s=MapDelivery(r);
                return new FulfillmentDispatchRow(s.Id,r.GetGuid(25),r.GetGuid(26),s.Kind,s.State,s.Version,s.Reason,s.Tracking,
                    s.WitnessedTracking,r.IsDBNull(27)?null:r.GetString(27),r.GetString(28),s.ReviewBasis,s.CanApproveCurrent,s.CanRetry,
                    s.ExpectedTracking,s.WitnessedNotice);
            },ct,id);
        var events=await Rows(c,tx,"""
            SELECT e.step_id,e.version,e.state,e.reason,e.observed_tracking,e.observed_status,e.http_status,e.notice,
                coalesce(a.operator_reason,e.operator_reason),e.recorded_at,a.command_id,a.order_revision,a.manifest_basis,audit.actor,e.observed_drive_thru,e.evidence_order_revision,e.evidence_basis
            FROM brickvault.fulfillment_dispatch_events e
            LEFT JOIN brickvault.fulfillment_dispatch_approvals a ON a.step_id=e.step_id AND a.step_version=e.version
            LEFT JOIN brickvault.audit audit ON audit.command_id=a.command_id
            JOIN brickvault.fulfillment_dispatch_steps s ON s.id=e.step_id JOIN brickvault.fulfillment_dispatch_targets t ON t.handoff_id=s.handoff_id
            WHERE t.order_id=$1 ORDER BY e.recorded_at DESC,e.step_id,e.version DESC
            """,r=>new FulfillmentDispatchEvent(r.GetGuid(0),r.GetInt32(1),r.GetString(2),r.GetString(3),r.IsDBNull(4)?null:r.GetString(4),
                r.IsDBNull(5)?null:r.GetString(5),Optional<int>(r,6),r.GetString(7),r.IsDBNull(8)?null:r.GetString(8),r.GetDateTime(9),
                Optional<Guid>(r,10),Optional<int>(r,11),r.IsDBNull(12)?null:r.GetString(12),r.IsDBNull(13)?null:r.GetString(13),Optional<bool>(r,14),Optional<int>(r,15),
                r.IsDBNull(16)?null:r.GetString(16)),ct,id);
        await tx.CommitAsync(ct);
        return new(rows,events);
    }

    internal async Task<Receipt> ResolveShipment(FulfillmentDispatchCommand cmd,Guid correlation,CancellationToken ct)
    {
        if(!OrderRevisions.ParseOrderId(cmd.OrderId,out var order) || cmd.CommandId==Guid.Empty || cmd.StepId==Guid.Empty ||
            cmd.ExpectedVersion<0 || !PublicationRules.ValidReason(cmd.Reason) || cmd.Action is not ("inspect" or "retry" or "approve-current"))
            throw Fault.Invalid();
        var hash=SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(new {operation="fulfillment-dispatch",cmd},Wire.Json));
        await using var c=await db.OpenConnectionAsync(ct);
        await using var tx=await c.BeginTransactionAsync(ct);
        await Migration.CheckWithin(c,tx,ct);
        if(await CommandJournal.Replay(c,tx,cmd.CommandId,hash,ct) is {} replay)return replay;
        // Freeze the local order, custody and manifest while the operator's decision is journaled.
        await using var guard=Query(c,tx,"SELECT pg_advisory_xact_lock(471139,65)");
        await guard.ExecuteNonQueryAsync(ct);
        var s=(await Rows(c,tx,DeliverySelect+" WHERE s.id=$1 AND t.order_id=$2 FOR UPDATE OF s",MapDelivery,ct,cmd.StepId,order)).SingleOrDefault();
        if(s is null || s.Version!=cmd.ExpectedVersion || s.ReviewBasis!=cmd.ExpectedBasis || s.State is not ("review" or "rejected"))
            throw new Fault(409,"dispatch_review_stale","Reload the latest shipment step before making a decision.");
        var (state,reason)=cmd.Action switch {
            "approve-current" when s.CanApproveCurrent => ("pending","revised_shipment_approved"),
            "inspect"=>("verify","operator_requested_read"),
            "retry" when s.CanRetry =>("pending","operator_reauthorized"),
            _=>throw new Fault(409,"dispatch_review_required","This step requires fresh remote evidence before this action.")
        };
        if(!await WriteDeliveryEvent(c,tx,s,state,reason,s.Store,null,null,cmd.CommandId,cmd.Reason,ct,renew:cmd.Action is "retry" or "approve-current"))
            throw new Fault(409,"dispatch_review_stale","Reload the shipment step.");
        if(cmd.Action=="approve-current")
        {
            await using var approve=Query(c,tx,"""
                INSERT INTO brickvault.fulfillment_dispatch_approvals(command_id,step_id,step_version,order_id,order_revision,manifest_basis,operator_reason)
                VALUES($1,$2,$3,$4,$5,$6,$7)
                """,cmd.CommandId,s.Id,s.Version+1,order,s.OrderRevision,s.ReviewBasis,cmd.Reason);
            await approve.ExecuteNonQueryAsync(ct);
        }
        var receipt=new Receipt(cmd.CommandId,s.Id,s.Version+1,"fulfillment-dispatch",correlation);
        await CommandJournal.Append(c,tx,receipt,hash,null,ct);
        await tx.CommitAsync(ct);
        return receipt;
    }
}
