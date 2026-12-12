using System.Data;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Npgsql;
using NpgsqlTypes;
using static BrickVault.Api.Database;

namespace BrickVault.Api;

internal abstract record BinLockWrite
{
    public required Guid CommandId { get; init; }
    public required int ExpectedVersion { get; init; }
    internal abstract string Kind { get; }

    internal virtual void Validate()
    {
        if (CommandId == Guid.Empty || ExpectedVersion is < 0 or int.MaxValue)
            throw new Fault(400, "invalid_bin_lock", "Supply the command identifier and the version you reviewed.");
    }

    internal byte[] Digest() => SHA256.HashData(Encoding.UTF8.GetBytes(
        Kind + "\n" + JsonSerializer.Serialize(this, GetType(), Wire.Json)));
}

internal sealed record BinLockPolicyCommand : BinLockWrite
{
    internal override string Kind => "bin-lock-policy";
    public required bool Enabled { get; init; }
}

internal sealed record BinLockCommand : BinLockWrite
{
    internal override string Kind => "bin-lock";
    public required Guid LocationId { get; init; }
    public required Guid? CatalogId { get; init; }
    public required int? CatalogRevision { get; init; }

    internal override void Validate()
    {
        base.Validate();
        if (LocationId == Guid.Empty || CatalogId == Guid.Empty || CatalogRevision is <= 0 ||
            CatalogId.HasValue != CatalogRevision.HasValue)
            throw new Fault(400, "invalid_bin_lock", "Choose a bin and a current catalog item, or clear both catalog fields to unlock.");
    }
}

internal sealed record BinLockPolicy(int Version, bool Enabled, Guid? CommandId);
internal sealed record BinLockPart(Guid CatalogId, string Source, string ItemNumber, string? Variant, int ColorId);
internal sealed record BinLockRow(Guid LocationId, int Version, Guid CommandId, BinLockPart? Part);
internal sealed record BinLockSnapshot(BinLockPolicy Policy, List<BinLockRow> Locks);

internal sealed class BinLocks(NpgsqlDataSource db)
{
    private const string PolicyFields = "version,enabled,command_id";
    private const string LockFields = "location_id,version,command_id,catalog_id,source,item_number,variant,color_id";

    private static BinLockPolicy Policy(NpgsqlDataReader r) => new(r.GetInt32(0), r.GetBoolean(1), r.GetGuid(2));

    private static BinLockRow Lock(NpgsqlDataReader r) => new(r.GetGuid(0), r.GetInt32(1), r.GetGuid(2),
        r.IsDBNull(3) ? null : new BinLockPart(r.GetGuid(3), r.GetString(4), r.GetString(5),
            r.IsDBNull(6) ? null : r.GetString(6), r.GetInt32(7)));

    public async Task<BinLockSnapshot> Snapshot(CancellationToken token)
    {
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(IsolationLevel.RepeatableRead, token);
        await LocationRegistry.BeginRead(connection, tx, token);
        var policy = (await Rows(connection, tx, $"""
            SELECT {PolicyFields} FROM brickvault.bin_lock_policy_events ORDER BY version DESC LIMIT 1
            """, Policy, token)).SingleOrDefault() ?? new BinLockPolicy(0, true, null);
        // An unlock is a new version. Omitting it would let a stale editor see version zero again.
        var locks = await Rows(connection, tx, $"""
            SELECT DISTINCT ON (location_id) {LockFields} FROM brickvault.bin_lock_events
            ORDER BY location_id,version DESC
            """, Lock, token);
        return new(policy, locks);
    }

    public Task<(BinLockPolicy Result, Guid Correlation)> Save(BinLockPolicyCommand input, Guid correlation, CancellationToken token) =>
        Save(input, correlation, $"SELECT {PolicyFields} FROM brickvault.bin_lock_policy_events WHERE command_id=$1", Policy, token);

    public Task<(BinLockRow Result, Guid Correlation)> Save(BinLockCommand input, Guid correlation, CancellationToken token) =>
        Save(input, correlation, $"SELECT {LockFields} FROM brickvault.bin_lock_events WHERE command_id=$1", Lock, token);

    private async Task<(T Result, Guid Correlation)> Save<T>(BinLockWrite input, Guid correlation,
        string savedQuery, Func<NpgsqlDataReader, T> read, CancellationToken token)
    {
        input.Validate();
        await using var connection = await db.OpenConnectionAsync(token);
        await using var tx = await connection.BeginTransactionAsync(token);
        await Migration.CheckWithin(connection, tx, token);
        var receipt = await SaveWithin(connection, tx, input, input.Digest(), correlation, token);
        // A retry returns its own immutable event even if the setting or bin has changed since.
        var saved = (await Rows(connection, tx, savedQuery, read, token, input.CommandId)).Single();
        await tx.CommitAsync(token);
        return (saved, receipt.CorrelationId);
    }

    internal static async Task<Receipt> SaveWithin(NpgsqlConnection connection, NpgsqlTransaction tx,
        BinLockWrite input, byte[] digest, Guid correlation, CancellationToken token)
    {
        if (await CommandJournal.Replay(connection, tx, input.CommandId, digest, token) is { } replay)
            return replay;
        var receipt = new Receipt(input.CommandId, Guid.NewGuid(), input.ExpectedVersion + 1, input.Kind, correlation);
        await CommandJournal.Append(connection, tx, receipt, digest, null, token);
        // The database serializes these events with incoming stock and captures the
        // exact source, part, variant and color from the specified catalog revision.
        await using var insert = input switch
        {
            BinLockPolicyCommand policy => Query(connection, tx, """
                INSERT INTO brickvault.bin_lock_policy_events(id,command_id,version,enabled) VALUES ($1,$2,$3,$4)
                """, receipt.EntityId, input.CommandId, receipt.Revision, policy.Enabled),
            BinLockCommand change => Query(connection, tx, """
                INSERT INTO brickvault.bin_lock_events(id,command_id,version,location_id,catalog_id,catalog_revision)
                VALUES ($1,$2,$3,$4,$5,$6)
                """, receipt.EntityId, input.CommandId, receipt.Revision, change.LocationId,
                Nullable(NpgsqlDbType.Uuid, change.CatalogId), Nullable(NpgsqlDbType.Integer, change.CatalogRevision)),
            _ => throw new InvalidOperationException()
        };
        if (await insert.ExecuteNonQueryAsync(token) != 1) throw new InvalidOperationException();
        return receipt;
    }

    internal static Fault? Rejection(string? constraint) => constraint switch
    {
        "bin_lock_conflict" => new(409, constraint, "This bin is locked. Review the part, color and catalog revision. Choose another bin or unlock it in Locations."),
        "bin_lock_stale" => new(409, constraint, "This bin lock changed. Review its current state in Locations before trying again."),
        "bin_lock_policy_stale" => new(409, constraint, "The workspace bin lock setting changed. Review the current setting before trying again."),
        "bin_lock_disabled" => new(409, constraint, "Bin locks are off. Enable them in Settings or continue without creating a lock."),
        "bin_lock_identity" => new(409, constraint, "Choose a current, confirmed part with a known color before locking this bin."),
        "bin_lock_state" => new(409, constraint, "Review the current lock in Locations. Unlock the bin before assigning another part or color."),
        "bin_lock_archived" => new(409, constraint, "Choose an active bin before creating a lock."),
        _ => null
    };
}
