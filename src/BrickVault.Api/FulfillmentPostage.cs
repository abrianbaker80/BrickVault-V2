using System.Security.Cryptography;
using System.Text.RegularExpressions;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentShipping
{
    internal const int MaxLabelBytes=8*1024*1024;
    internal const int MaxPostageRequestBytes=12*1024*1024;

    internal async Task<Receipt> Postage(ParcelPostageCommand cmd,Guid correlation,CancellationToken ct)
    {
        var order=Order(cmd.OrderId);
        if(cmd.CommandId==Guid.Empty || cmd.ParcelId==Guid.Empty || cmd.ExpectedRevision<1 || cmd.ExpectedPackVersion<1 ||
            !cmd.DestinationConfirmed) throw Fault.Invalid();
        if(cmd.ExistingPostageId is null)
        {
            if(!Text(cmd.Carrier,100)||!Text(cmd.Service,120)||!Text(cmd.PurchaseReference,160)||!TrackingSupplied(cmd.TrackingNumber)||
                cmd.Currency is null || !Regex.IsMatch(cmd.Currency,"\\A[A-Z]{3}\\z") ||
                cmd.ActualCost is not >=0 or >=1000000000 || decimal.Round(cmd.ActualCost.Value,4)!=cmd.ActualCost.Value)
                throw new Fault(400,"postage_evidence_required","Enter the service, tracking number, external purchase reference, actual postage and currency.");
            if(cmd.LabelPdf is {} pdf && (pdf.Length<8 || pdf.Length>MaxLabelBytes || !pdf.AsSpan().StartsWith("%PDF-"u8) ||
                pdf.AsSpan(Math.Max(0,pdf.Length-1024)).IndexOf("%%EOF"u8)<0))
                throw new Fault(400,"invalid_label_pdf","Choose the carrier's PDF label (up to 8 MiB).");
        }
        else if(cmd.ExistingPostageId==Guid.Empty || cmd.Carrier is not null || cmd.Service is not null ||
            cmd.PurchaseReference is not null || cmd.TrackingNumber is not null || cmd.LabelPdf is not null || cmd.ActualCost is not null || cmd.Currency is not null)
            throw Fault.Invalid();
        var digest=Hash("fulfillment-postage",cmd);
        await using var c=await db.OpenConnectionAsync(ct);
        await using var tx=await c.BeginTransactionAsync(System.Data.IsolationLevel.ReadCommitted,ct);
        await Migration.CheckWithin(c,tx,ct);
        if(await CommandJournal.Replay(c,tx,cmd.CommandId,digest,ct) is {} replay) return replay;
        var opening=await LockShipping(c,tx,order,ct);
        var dest=await Destination(c,tx,order,cmd.ExpectedRevision,cmd.ExpectedAddressReviewId,ct);
        var parcel=await CurrentParcel(c,tx,order,cmd.ParcelId,cmd.ExpectedPackVersion,opening,ct);
        if (opening && cmd.FinishedPacks is not null) throw Stale();
        var packs = opening ? null : await FulfillmentCustody.VerifyPostage(c, tx, order, parcel.Id, cmd.FinishedPacks, ct);
        var postage=cmd.ExistingPostageId??cmd.CommandId;
        if(!cmd.ExistingPostageId.HasValue)
        {
            try
            {
                await using var write=Query(c,tx,"""
                    INSERT INTO brickvault.fulfillment_postage(id,parcel_id,carrier,service,purchase_reference,currency,actual_cost,tracking_number,label_pdf,label_digest)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                    """,postage,parcel.Id,cmd.Carrier!,cmd.Service!,cmd.PurchaseReference!,cmd.Currency!,decimal.Round(cmd.ActualCost!.Value,4),cmd.TrackingNumber!,
                    Nullable(NpgsqlDbType.Bytea,cmd.LabelPdf),Nullable(NpgsqlDbType.Bytea,cmd.LabelPdf is null?null:SHA256.HashData(cmd.LabelPdf)));
                await write.ExecuteNonQueryAsync(ct);
            }
            catch (PostgresException ex) when (ex.ConstraintName == "opening_shipping_stale") { throw Stale(); }
            catch(PostgresException ex) when(ex.ConstraintName=="fulfillment_postage_purchase")
            {throw new Fault(409,"postage_already_recorded","This carrier purchase was recorded already. Open the existing record.");}
        }
        var lines=await Lines(c,tx,order,parcel.Id,opening,ct);
        if (lines.Count == 0 || lines.Sum(line => (long)line.Quantity) != parcel.PackedQuantity) throw Stale();
        var paid=(await Rows(c,tx,"""
            SELECT carrier,service,purchase_reference,actual_cost,currency,tracking_number FROM brickvault.fulfillment_postage WHERE id=$1 AND parcel_id=$2
            """,r=>new PaidParcel(r.GetString(0),r.GetString(1),r.GetString(2),r.GetDecimal(3),r.GetString(4),r.GetString(5)),
            ct,postage,parcel.Id)).SingleOrDefault() ?? throw Stale();
        var html=FulfillmentPrint.Render("postage",cmd.OrderId,dest.Revision,"Letter",cmd.CommandId,parcel,dest,lines,paid);
        await InsertDoc(c,tx,cmd.CommandId,"postage",order,dest.Revision,dest.ReviewId,parcel,postage,"Letter",html,ct,packs);
        return await Finish(c,tx,cmd.CommandId,correlation,"fulfillment-postage",digest,ct);
    }
    private static bool TrackingSupplied(string? number) => number is not null && Text(number,150) && !number.Contains(',') && number.Any(char.IsLetterOrDigit) &&
        number.ToUpperInvariant() is not ("NONE" or "UNKNOWN" or "UNTRACKED" or "N/A" or "TBD" or "PENDING" or "NO TRACKING" or "NOT TRACKED");

    private static bool Text(string? value,int limit) => value is {Length:>0} && value.Length<=limit &&
        value.Trim()==value && !value.Any(char.IsControl);

    internal async Task<ShippingFile> File(string orderId,Guid document,bool label,CancellationToken ct)
    {
        await using var c=await db.OpenConnectionAsync(ct);
        const string print="""
            SELECT content,digest FROM brickvault.fulfillment_shipping_documents WHERE order_id=$1 AND id=$2
            """;
        const string pdf="""
            SELECT p.label_pdf,p.label_digest FROM brickvault.fulfillment_shipping_documents d
            JOIN brickvault.fulfillment_postage p ON p.id=d.postage_id
            WHERE d.order_id=$1 AND d.id=$2 AND p.label_pdf IS NOT NULL
            """;
        var data=(await Rows(c,null,label?pdf:print,r=>(Bytes:r.GetFieldValue<byte[]>(0),Hash:r.GetFieldValue<byte[]>(1)),ct,Order(orderId),document)).SingleOrDefault();
        if(data.Bytes is null) throw new Fault(404,"shipping_document_unknown","This order has no such document or label.");
        if(!CryptographicOperations.FixedTimeEquals(SHA256.HashData(data.Bytes),data.Hash))
            throw new Fault(500,"shipping_document_integrity","The stored document did not pass its integrity check.");
        return new(data.Bytes,label?"application/pdf":"text/html; charset=utf-8",label?$"carrier-label-{document:D}.pdf":null);
    }
}
