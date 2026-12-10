using System.Text.RegularExpressions;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentShipping
{
    internal async Task<FulfillmentRefundPage> Refunds(string orderId, CancellationToken ct)
    {
        await using var connection = await db.OpenConnectionAsync(ct);
        var reviews = await Rows(connection, null, """
            SELECT sequence_no,status,evidence,external_reference,amount,currency,recorded_at
            FROM brickvault.fulfillment_refund_reviews WHERE order_id=$1 ORDER BY sequence_no DESC
            """, r => new FulfillmentRefundReview(r.GetInt32(0), r.GetString(1), r.GetString(2), StringOrNull(r,3),
                Optional<decimal>(r,4), StringOrNull(r,5), r.GetDateTime(6)), ct, Order(orderId));
        return new(reviews);
    }

    internal async Task<Receipt> ReviewRefund(FulfillmentRefundCommand cmd, Guid correlation, CancellationToken ct)
    {
        var order = Order(cmd.OrderId);
        if (cmd.CommandId == Guid.Empty || cmd.ExpectedRevision < 1 || cmd.ExpectedSequence < 0 ||
            cmd.Status is not ("review" or "no-refund" or "observed") || !Text(cmd.Evidence,500)) throw Fault.Invalid();
        if (cmd.Status == "observed")
        {
            if (!Text(cmd.ExternalReference,160) || cmd.Amount is not >0 or >=1000000000 ||
                decimal.Round(cmd.Amount.Value,4) != cmd.Amount.Value || cmd.Currency is null ||
                !Regex.IsMatch(cmd.Currency,"\\A[A-Z]{3}\\z")) throw Fault.Invalid();
        }
        else if (cmd.Amount.HasValue || cmd.ExternalReference is not null || cmd.Currency is not null) throw Fault.Invalid();
        var digest = Hash("fulfillment-refund", cmd);
        await using var c = await db.OpenConnectionAsync(ct);
        await using var tx = await c.BeginTransactionAsync(ct);
        await Migration.CheckWithin(c,tx,ct);
        if (await CommandJournal.Replay(c,tx,cmd.CommandId,digest,ct) is {} replay) return replay;
        await Lock(c,tx,ct);
        await using var insert = Query(c, tx, """
            INSERT INTO brickvault.fulfillment_refund_reviews(id,order_id,revision,sequence_no,status,evidence,external_reference,amount,currency)
            SELECT $1,q.order_id,q.revision,$4+1,$5,$6,$7,$8,$9 FROM brickvault.fulfillment_order_queue q
            WHERE q.order_id=$2 AND q.revision=$3 AND $4=(SELECT coalesce(max(sequence_no),0)
                FROM brickvault.fulfillment_refund_reviews WHERE order_id=q.order_id)
            """, cmd.CommandId, order, cmd.ExpectedRevision, cmd.ExpectedSequence, cmd.Status, cmd.Evidence,
            Nullable(NpgsqlDbType.Text,cmd.ExternalReference), Nullable(NpgsqlDbType.Numeric,cmd.Amount), Nullable(NpgsqlDbType.Text,cmd.Currency));
        try
        {
            if (await insert.ExecuteNonQueryAsync(ct) != 1) throw Stale();
        }
        catch (PostgresException ex) when (ex.ConstraintName == "fulfillment_observed_refund_reference")
        {
            throw new Fault(409,"refund_already_observed","This external refund reference already has a receipt on this order.");
        }
        return await Finish(c,tx,cmd.CommandId,correlation,"fulfillment-refund",digest,ct);
    }
}
