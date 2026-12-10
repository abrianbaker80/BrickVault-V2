using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;
using Npgsql;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FinancialReports
{
    private const string AllocationKind = "financial-invoice-allocation";
    private const string AllocationClosed = "financial-invoice-allocation-closed";

    internal async Task<Receipt> RecordInvoiceAllocation(FinancialInvoiceCommand cmd, Guid correlation, CancellationToken token)
    {
        if (cmd.CommandId == Guid.Empty || cmd.ComponentId == Guid.Empty || cmd.DeliveryId == Guid.Empty ||
            cmd.ExpectedPurchaseRevision < 1 || cmd.AmountMinor is < 1 or > 100000000 || !Text(cmd.Evidence,500))
            throw Fault.Invalid();

        var digest = SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(cmd, Json));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection,tx,token);
        if (await CommandJournal.Replay(connection,tx,cmd.CommandId,digest,token) is { } replay) return replay;
        await using (var guard = Query(connection,tx,"""
            SELECT p.revision FROM brickvault.purchases p
            JOIN brickvault.purchase_invoice_components i ON i.purchase_id=p.id WHERE i.id=$1 FOR UPDATE OF p
            """,cmd.ComponentId))
            if (await guard.ExecuteScalarAsync(token) is not int revision || revision!=cmd.ExpectedPurchaseRevision)
                throw new Fault(409,"financial_invoice_changed","Reload the purchase invoice and review its remaining allocation.");
        await using var write = Query(connection,tx,"""
            INSERT INTO brickvault.financial_invoice_allocations(id,component_id,delivery_id,amount_minor,evidence)
            VALUES($1,$2,$3,$4,$5)
            """,cmd.CommandId,cmd.ComponentId,cmd.DeliveryId,cmd.AmountMinor,cmd.Evidence);
        try { await write.ExecuteNonQueryAsync(token); }
        catch (PostgresException ex) when (ex.ConstraintName=="financial_invoice_allocation_invalid")
        {
            throw new Fault(409,"financial_invoice_allocation_invalid",
                "Choose an original receipt from this purchase and keep the allocation within the current unassigned amount.");
        }
        var receipt = new Receipt(cmd.CommandId,cmd.CommandId,1,AllocationKind,correlation);
        await CommandJournal.Append(connection,tx,receipt,digest,null,token);
        await tx.CommitAsync(token);
        return receipt;
    }

    internal async Task<Receipt> AllocationReceipt(Guid commandId, CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        var receipt = await AllocationCommand(connection,null,commandId,token);
        if (receipt is null || receipt.Kind is not (AllocationKind or AllocationClosed))
            throw new Fault(404,"financial_allocation_receipt_missing","No committed invoice allocation was found for this command.");
        return receipt;
    }

    internal async Task<Receipt> CloseInvoiceAllocation(FinancialInvoiceClosureCommand cmd,Guid correlation,CancellationToken token)
    {
        if (cmd.CommandId == Guid.Empty || cmd.ClientDigest is null || !Regex.IsMatch(cmd.ClientDigest,"\\A[a-f0-9]{64}\\z") ||
            !Text(cmd.InspectionEvidence,500)) throw Fault.Invalid();
        var digest = SHA256.HashData(JsonSerializer.SerializeToUtf8Bytes(cmd,Json));
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection,tx,token);
        // The original save and an inspected closure compete on the same command ID.
        await using (var guard=Query(connection,tx,"SELECT pg_advisory_xact_lock(hashtextextended($1::text, 44318))",cmd.CommandId))
            await guard.ExecuteNonQueryAsync(token);
        if (await AllocationCommand(connection,tx,cmd.CommandId,token) is { } existing)
        {
            if (existing.Kind==AllocationKind) return existing;
            if (existing.Kind==AllocationClosed) return (await CommandJournal.Replay(connection,tx,cmd.CommandId,digest,token))!;
            throw new Fault(409,"command_mismatch","This ID identifies a different command.");
        }
        await using var write=Query(connection,tx,"""
            INSERT INTO brickvault.financial_invoice_allocation_closures(id,client_digest,inspection_evidence)
            VALUES($1,$2,$3)
            """,cmd.CommandId,cmd.ClientDigest,cmd.InspectionEvidence);
        await write.ExecuteNonQueryAsync(token);
        var receipt=new Receipt(cmd.CommandId,cmd.CommandId,1,AllocationClosed,correlation);
        await CommandJournal.Append(connection,tx,receipt,digest,null,token);
        await tx.CommitAsync(token);
        return receipt;
    }

    private static async Task<Receipt?> AllocationCommand(NpgsqlConnection c,NpgsqlTransaction? tx,Guid commandId,CancellationToken token)
    {
        var rows = await Rows(c,tx,"""
            SELECT command_id,entity_id,revision,kind,correlation_id FROM brickvault.commands
            WHERE command_id=$1
            """,r=>new Receipt(r.GetGuid(0),r.GetGuid(1),r.GetInt32(2),r.GetString(3),r.GetGuid(4)),
            token,commandId);
        return rows.SingleOrDefault();
    }

    private static async Task<List<FinancialInvoiceCandidate>> InvoiceCandidates(NpgsqlConnection c,NpgsqlTransaction tx,
        CancellationToken token)
    {
        var candidates = await Rows(c,tx,"""
            SELECT r.id,r.purchase_id,r.purchase_revision,r.component_kind,r.currency,r.residual_minor,r.source,
                s.delivery_id,d.reference,s.quantity
            FROM brickvault.financial_invoice_residuals r
            JOIN brickvault.financial_supplier_layers s ON s.purchase_id=r.purchase_id
            JOIN brickvault.deliveries d ON d.id=s.delivery_id
            WHERE r.residual_minor<>0 AND r.component_kind<>'unclassified'
            ORDER BY r.recorded_at,s.original_receipt_at,s.delivery_id
            """,r=>(Id:r.GetGuid(0),Purchase:r.GetGuid(1),Revision:r.GetInt32(2),Kind:r.GetString(3),Currency:r.GetString(4),
                Residual:checked((int)r.GetInt64(5)),Source:r.GetString(6),
                Receipt:new FinancialAllocationReceipt(r.GetGuid(7),r.GetString(8),r.GetInt32(9))),token);
        return candidates.GroupBy(row=>(row.Id,row.Purchase,row.Revision,row.Kind,row.Currency,row.Residual,row.Source)).
            Select(group=>new FinancialInvoiceCandidate(group.Key.Id,group.Key.Purchase,group.Key.Revision,group.Key.Kind,
                group.Key.Currency,group.Key.Residual,group.Key.Source,group.Select(row=>row.Receipt).ToArray())).ToList();
    }
}
