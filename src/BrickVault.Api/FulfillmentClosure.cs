using System.Text.RegularExpressions;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal sealed partial class FulfillmentShipping
{
    internal async Task<Receipt> CloseMissing(FulfillmentClosureCommand cmd, Guid correlation, CancellationToken ct)
    {
        var order = Order(cmd.OrderId);
        if (cmd.CommandId == Guid.Empty || !Text(cmd.Reason, 500) || cmd.ClientDigest is null ||
            !Regex.IsMatch(cmd.ClientDigest, "\\A[a-f0-9]{64}\\z") ||
            cmd.OriginalKind is not ("fulfillment-custody" or "fulfillment-opening-reservation" or "fulfillment-opening-pick" or "fulfillment-opening-pack" or "fulfillment-opening-handoff" or "fulfillment-document" or "fulfillment-address" or
                "fulfillment-postage" or "fulfillment-dispatch" or "fulfillment-refund" or "financial-settlement"))
            throw Fault.Invalid();

        await using var connection = await db.OpenConnectionAsync(ct);
        await using var tx = await connection.BeginTransactionAsync(ct);
        await Migration.CheckWithin(connection, tx, ct);
        // Serialize with every potentially delayed original command, including a request on another API instance.
        await using var guard = Query(connection, tx, "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 44318))", cmd.CommandId);
        await guard.ExecuteNonQueryAsync(ct);
        await using var find = Query(connection, tx, "SELECT kind FROM brickvault.commands WHERE command_id=$1", cmd.CommandId);
        var kind = await find.ExecuteScalarAsync(ct) as string;
        var digest = Hash("fulfillment-closure", cmd);
        if (kind == "fulfillment-closure") return (await CommandJournal.Replay(connection, tx, cmd.CommandId, digest, ct))!;
        if (kind == cmd.OriginalKind)
        {
            await using var query = Query(connection, tx, "SELECT entity_id,revision,correlation_id FROM brickvault.commands WHERE command_id=$1",cmd.CommandId);
            await using var reader = await query.ExecuteReaderAsync(ct);
            await reader.ReadAsync(ct);
            return new(cmd.CommandId, reader.GetGuid(0), reader.GetInt32(1), kind, reader.GetGuid(2));
        }
        if (kind is not null) throw new Fault(409, "command_mismatch", "This ID identifies a different command.");
        // A closure is part of the evidence for any new reservation.
        await Lock(connection, tx, ct);
        await using var insert = Query(connection, tx, """
            INSERT INTO brickvault.fulfillment_command_closures(command_id,order_id,original_kind,client_digest,inspection_reason)
            VALUES ($1,$2,$3,$4,$5)
            """, cmd.CommandId, order, cmd.OriginalKind, cmd.ClientDigest, cmd.Reason);
        await insert.ExecuteNonQueryAsync(ct);
        return await Finish(connection, tx, cmd.CommandId, correlation, "fulfillment-closure", digest, ct);
    }
}
