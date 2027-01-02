using System.Data;
using System.Security.Cryptography;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentShipping(NpgsqlDataSource db)
{
    private static Fault Stale() => new(409, "shipping_basis_changed", "Reload the order, parcel and destination before confirming this shipment.");
    private static long Order(string value) => OrderRevisions.ParseOrderId(value, out var id) ? id : throw Fault.Invalid();
    private static NpgsqlParameter Uuid(Guid? value) => Nullable(NpgsqlDbType.Uuid, value);
    private static byte[] Hash<T>(string operation, T data) => SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(new { operation, data }, Wire.Json));

    internal async Task<FulfillmentShippingPage> Page(string orderId, Guid? before, CancellationToken ct, int finishedSupported = 0, bool finishedPostage = false)
    {
        var id = Order(orderId);
        await using var c = await db.OpenConnectionAsync(ct);
        await using var tx = await c.BeginTransactionAsync(IsolationLevel.RepeatableRead, ct);
        await Migration.CheckWithin(c, tx, ct);
        var context = (await Rows(c, tx, """
            SELECT revision,address_state,review_id,
                contents_trusted AND address_state IN ('original','approved') AND NOT pickup AND NULLIF(trim(shipping_method),'') IS NOT NULL
            FROM brickvault.fulfillment_order_queue WHERE order_id=$1 AND revision IS NOT NULL
            """, r => (Revision:r.GetInt32(0), State:r.GetString(1), Review:Optional<Guid>(r,2), Eligible:r.GetBoolean(3)), ct, id)).SingleOrDefault();
        if (context.Revision == 0) throw new Fault(404,"fulfillment_order_unknown","The order has no accepted revision.");
        var scope = await OpeningPicks.Scope(c, tx, id, ct);
        var opening = scope.OpeningReady;
        var version = 0;
        List<OpeningParcel> history = [];
        if (opening.HasValue)
        {
            await using var seq = Query(c, tx, "SELECT coalesce(max(version),0) FROM brickvault.opening_custody_versions WHERE remote_order=$1", id);
            version = (int)(await seq.ExecuteScalarAsync(ct))!;
            if (version > 0) history = await OpeningPicks.ParcelHistory(c, tx, id, ct);
        }
        var eligible = context.Eligible && !scope.Blocked;
        List<ShippingLine> lines = scope.Blocked ? [] : await Lines(c, tx, id, null, opening.HasValue, ct);
        var parcels = await Parcels(c, tx, id, null, opening.HasValue, ct);
        if (before.HasValue && !(await Rows(c,tx,"SELECT 1 FROM brickvault.fulfillment_shipping_documents WHERE order_id=$1 AND id=$2",r=>r.GetInt32(0),ct,id,before.Value)).Any())
            throw new Fault(400,"invalid_shipping_cursor","This cursor does not belong to the order.");
        if (!finishedPostage)
        {
            await using var required = Query(c, tx, """
                SELECT 1 FROM brickvault.fulfillment_shipping_documents WHERE order_id=$1 AND finished_packs IS NOT NULL LIMIT 1
                """, id);
            if (await required.ExecuteScalarAsync(ct) is not null)
                throw new Fault(426, "finished_postage_upgrade_required", "Update Workbench to review the postage for this order.");
        }
        var docs = await Rows(c,tx,"""
            SELECT d.id,d.kind,d.format,d.parcel_id,d.revision,d.pack_version,d.issued_at,encode(d.digest,'hex'),
                p.id,p.carrier,p.service,p.purchase_reference,p.actual_cost,p.currency,p.tracking_number,p.label_digest IS NOT NULL,d.address_review_id,d.finished_packs
            FROM brickvault.fulfillment_shipping_documents d LEFT JOIN brickvault.fulfillment_postage p ON p.id=d.postage_id
            WHERE d.order_id=$1 AND ($2::uuid IS NULL OR (d.issued_at,d.id) <
                (SELECT issued_at,id FROM brickvault.fulfillment_shipping_documents WHERE id=$2 AND order_id=$1))
            ORDER BY d.issued_at DESC,d.id DESC LIMIT 26
            """, r => new ShippingDocumentRow(r.GetGuid(0),r.GetString(1),r.GetString(2),Optional<Guid>(r,3),r.GetInt32(4),
                Optional<int>(r,5),r.GetDateTime(6),r.GetString(7),Optional<Guid>(r,8),StringOrNull(r,9),StringOrNull(r,10),
                StringOrNull(r,11),Optional<decimal>(r,12),StringOrNull(r,13),StringOrNull(r,14),r.GetBoolean(15),Optional<Guid>(r,16))
                {
                    FinishedPacks = r.IsDBNull(17) ? null :
                        JsonSerializer.Deserialize<FinishedPostagePack[]>(r.GetString(17), Wire.Json) ?? throw new InvalidOperationException()
                }, ct,id,Uuid(before));
        var finished = await FinishedFulfillmentSource.Read(c, tx, id, finishedSupported, ct);
        var destination = eligible ? (await FulfillmentOrders.ShippingDestination(c,tx,id,ct)).Address : null;
        await tx.CommitAsync(ct);
        return new(orderId,context.Revision,context.State,context.Review,eligible,opening.HasValue,scope.MissingOpeningClaim,version,history,destination,PickBasis(lines, finished.Count != 0),lines,parcels,
            docs.Take(25).ToArray(),docs.Count>25?docs[24].Id:null) {
            ProtectedOpening = scope.Protected,
            Finished = finished.Count == 0 ? null : finished
        };
    }

    internal async Task<Receipt> CommandReceipt(Guid command,CancellationToken ct)
    {
        await using var c=await db.OpenConnectionAsync(ct);
        var rows=await Rows(c,null,"""
            SELECT command_id,entity_id,revision,kind,correlation_id FROM brickvault.commands
            WHERE command_id=$1 AND (kind LIKE 'fulfillment-%' OR kind='financial-settlement')
            """,r=>new Receipt(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetString(3),r.GetGuid(4)),ct,command);
        return rows.SingleOrDefault() ?? throw new Fault(404,"fulfillment_receipt_missing","No committed fulfillment receipt was found.");
    }

    private static string? StringOrNull(NpgsqlDataReader r,int i) => r.IsDBNull(i)?null:r.GetString(i);
    private static string PickBasis(List<ShippingLine> lines, bool separateFinished) =>
        Convert.ToHexString(Hash(separateFinished ? "pick-plan-with-separate-finished" : "pick-plan", lines));
    private static async Task<bool> LockShipping(NpgsqlConnection c, NpgsqlTransaction tx, long order, CancellationToken ct)
    {
        await OpeningPicks.LockAdmission(c, tx, ct);
        await Lock(c, tx, ct);
        await using var guard = Query(c, tx, "SELECT pg_advisory_xact_lock(471139,66)");
        await guard.ExecuteNonQueryAsync(ct);
        var scope = await OpeningPicks.Scope(c, tx, order, ct);
        if (scope.Blocked) throw Stale();
        return scope.OpeningReady.HasValue;
    }

    private static Task<List<FulfillmentParcel>> Parcels(NpgsqlConnection c,NpgsqlTransaction tx,long id,Guid? parcel,bool opening,CancellationToken ct) =>
        Rows(c,tx,opening ? """
            SELECT id,label,tote_code,pack_version,coalesce(shipped,packed_quantity),handoff_id
            FROM brickvault.opening_shipping_parcels
            WHERE order_id=$1 AND ($2::uuid IS NULL OR id=$2) ORDER BY label,id
            """ : """
            SELECT p.id,p.label,p.tote_code,s.pack_version,s.packed_quantity,s.handoff_event_id
            FROM brickvault.fulfillment_parcels p JOIN brickvault.fulfillment_parcel_status s ON s.parcel_id=p.id
            WHERE p.order_id=$1 AND ($2::uuid IS NULL OR p.id=$2) ORDER BY p.label,p.id
            """,r=>new FulfillmentParcel(r.GetGuid(0),r.GetString(1),r.GetString(2),r.GetInt32(3),r.GetInt32(4),Optional<Guid>(r,5)),ct,id,Uuid(parcel));

    private static Task<List<ShippingLine>> Lines(NpgsqlConnection c,NpgsqlTransaction tx,long id,Guid? parcel,bool opening,CancellationToken ct)
    {
        if (opening)
        {
            return Rows(c,tx,"""
                SELECT listing,bin_code,item_number,item_name,color_id,condition_code,quantity,position_id
                FROM brickvault.opening_shipping_lines
                WHERE order_id=$1 AND parcel_id IS NOT DISTINCT FROM $2
                ORDER BY bin_code COLLATE "C",listing COLLATE "C",position_id,claim_id
                """,r=>new ShippingLine(r.GetString(0),r.GetString(1),r.GetString(2),r.GetString(3),r.GetInt32(4),
                    r.GetString(5),r.GetInt32(6),r.GetGuid(7),""),ct,id,Uuid(parcel));
        }
        const string pick = """
            SELECT inventory_id::text,bin_code,item_number,item_name,color_id,condition,quantity,position_id,variant_details
            FROM brickvault.fulfillment_pick_plan WHERE order_id=$1 ORDER BY bin_code,inventory_id,position_id
            """;
        const string pack = """
            SELECT inventory_id::text,bin_code,item_number,item_name,color_id,condition,quantity,position_id,variant_details
            FROM brickvault.fulfillment_packed_lines WHERE order_id=$1 AND parcel_id=$2 ORDER BY inventory_id,position_id
            """;
        return Rows(c,tx,parcel.HasValue?pack:pick,r=>new ShippingLine(r.GetString(0),r.GetString(1),r.GetString(2),
            r.GetString(3),Optional<int>(r,4),r.GetString(5),r.GetInt32(6),r.GetGuid(7),r.GetString(8)),ct,parcel.HasValue?[id,parcel.Value]:[id]);
    }

    private static async Task Lock(NpgsqlConnection c,NpgsqlTransaction tx,CancellationToken ct)
    {
        await using var guard=Query(c,tx,"SELECT pg_advisory_xact_lock(471139,65)");
        await guard.ExecuteNonQueryAsync(ct);
    }

    internal async Task<Receipt> Document(ShippingDocumentCommand cmd,Guid correlation,CancellationToken ct)
    {
        var order=Order(cmd.OrderId);
        if(cmd.CommandId==Guid.Empty || cmd.ExpectedRevision<1 || cmd.Kind is not ("pick" or "packing") ||
            cmd.Format is not ("A4" or "Letter") || (cmd.Kind=="pick")!=(!cmd.ParcelId.HasValue) ||
            (cmd.ParcelId.HasValue != cmd.ExpectedPackVersion.HasValue)) throw Fault.Invalid();
        var digest=Hash("fulfillment-document",cmd);
        await using var c=await db.OpenConnectionAsync(ct);
        await using var tx=await c.BeginTransactionAsync(ct);
        await Migration.CheckWithin(c,tx,ct);
        if(await CommandJournal.Replay(c,tx,cmd.CommandId,digest,ct) is {} replay) return replay;
        var opening=await LockShipping(c,tx,order,ct);
        FulfillmentDestination? dest=null;
        FulfillmentParcel? parcel=null;
        if(cmd.Kind=="packing")
        {
            dest=await Destination(c,tx,order,cmd.ExpectedRevision,cmd.ExpectedAddressReviewId,ct);
            parcel=await CurrentParcel(c,tx,order,cmd.ParcelId!.Value,cmd.ExpectedPackVersion!.Value,opening,ct);
            if (!opening)
            {
                var builds = await FinishedFulfillmentSource.Read(c, tx, order, 3, ct);
                if (builds.Any(b => b.ParcelId == parcel.Id && (b.Review || !b.Reserved))) throw Stale();
            }
        }
        else
        {
            await using var revision=Query(c,tx,"SELECT revision FROM brickvault.fulfillment_order_queue WHERE order_id=$1 AND contents_trusted",order);
            if(await revision.ExecuteScalarAsync(ct) is not int v || v!=cmd.ExpectedRevision) throw Stale();
        }
        var separateFinished = cmd.Kind == "pick" &&
            (await FinishedFulfillmentSource.Read(c, tx, order, 3, ct)).Count != 0;
        var lines=await Lines(c,tx,order,cmd.ParcelId,opening,ct);
        if(lines.Count==0 || (parcel is not null && lines.Sum(line => (long)line.Quantity) != parcel.PackedQuantity) ||
            (cmd.Kind=="pick" && PickBasis(lines, separateFinished)!=cmd.ExpectedPickBasis)) throw Stale();
        var html=FulfillmentPrint.Render(cmd.Kind,cmd.OrderId,cmd.ExpectedRevision,cmd.Format,cmd.CommandId,parcel,dest,lines,null,opening,separateFinished);
        await InsertDoc(c,tx,cmd.CommandId,cmd.Kind,order,cmd.ExpectedRevision,dest?.ReviewId,parcel,null,cmd.Format,html,ct);
        return await Finish(c,tx,cmd.CommandId,correlation,"fulfillment-document",digest,ct);
    }

    private static async Task<FulfillmentDestination> Destination(NpgsqlConnection c,NpgsqlTransaction tx,long order,int version,Guid? review,CancellationToken ct)
    {
        var dest=await FulfillmentOrders.ShippingDestination(c,tx,order,ct);
        if(dest.Revision!=version || dest.ReviewId!=review) throw Stale();
        return dest;
    }
    private static async Task<FulfillmentParcel> CurrentParcel(NpgsqlConnection c,NpgsqlTransaction tx,long id,Guid parcel,int version,bool opening,CancellationToken ct)
    {
        var row=(await Parcels(c,tx,id,parcel,opening,ct)).SingleOrDefault();
        if(row is null || row.PackVersion!=version || row.PackedQuantity<=0 || row.HandoffEventId.HasValue) throw Stale();
        return row;
    }
    private static async Task InsertDoc(NpgsqlConnection c,NpgsqlTransaction tx,Guid command,string kind,long order,int revision,
        Guid? review,FulfillmentParcel? parcel,Guid? postage,string format,byte[] html,CancellationToken ct,
        IReadOnlyList<FinishedPostagePack>? packs = null)
    {
        await using var insert=Query(c,tx,"""
            INSERT INTO brickvault.fulfillment_shipping_documents
                (id,kind,order_id,revision,address_review_id,parcel_id,pack_version,postage_id,format,content,digest,finished_packs)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
            """,command,kind,order,revision,Uuid(review),Uuid(parcel?.Id),Nullable(NpgsqlDbType.Integer,parcel?.PackVersion),
                Uuid(postage),format,html,SHA256.HashData(html),
                Nullable(NpgsqlDbType.Jsonb, packs is null ? null : JsonSerializer.Serialize(packs, Wire.Json)));
        try { await insert.ExecuteNonQueryAsync(ct); }
        catch (PostgresException ex) when (ex.ConstraintName is "opening_shipping_stale" or "finished_postage_stale") { throw Stale(); }
    }
    private static async Task<Receipt> Finish(NpgsqlConnection c,NpgsqlTransaction tx,Guid id,Guid correlation,string kind,byte[] hash,CancellationToken ct)
    {
        var receipt=new Receipt(id,id,1,kind,correlation);
        await CommandJournal.Append(c,tx,receipt,hash,null,ct);
        await tx.CommitAsync(ct);
        return receipt;
    }
}
