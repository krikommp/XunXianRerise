using System.Security.Cryptography;
using Server;

namespace XunXian.Persistence;

public sealed record CharacterResidence(byte HomeLine, ulong? Guild);
public sealed record SavedBuff(ushort Serial, ushort Group, long Expires, long? NextPulse = null, int Interval = 0, int Amount = 0);
public sealed record SavedCooldown(int Group, long Ready);
public sealed record CharacterTiming(SavedBuff[] Buffs, SavedCooldown[] Cooldowns);
public sealed record CharacterSnapshot(ulong Id, ulong Account, long Revision, byte[] Save,
    CharacterResidence? Residence = null, long GameTick = 0, CharacterTiming? Timing = null);
public sealed record CharacterWrite(ulong Id, ulong Account, long ExpectedRevision, Guid OperationId, byte[] Save,
    CharacterResidence? Residence = null, long? GameTick = null, CharacterTiming? Timing = null);
public sealed record CharacterReceipt(long Revision, bool Replayed);
public sealed record CharacterCheckpoint(
    ulong Id, ulong Account, int Scene, int Line,
    float X, float Y, float Z,
    CharacterTiming? Timing, long GameTick);
public sealed record CheckpointFailure(ulong Id, string Reason);
public sealed record CheckpointBatchResult(
    IReadOnlyList<ulong> Committed,
    IReadOnlyList<CheckpointFailure> Failed);
public sealed class CharacterConflictException(string message) : IOException(message);

public sealed class SqliteCharacterStore : IDisposable
{
    private readonly string path;
    private readonly Lock gate = new();
    private SqliteDatabase? connection;
    private bool disposed;

    public SqliteCharacterStore(string path)
    {
        this.path = Path.GetFullPath(path);
        var db = OpenFresh();
        try
        {
            Initialize(db);
            connection = db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    private static void Initialize(SqliteDatabase db)
    {
        db.Execute("""
            CREATE TABLE IF NOT EXISTS character_state (
                id TEXT PRIMARY KEY, account TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 4),
                revision INTEGER NOT NULL CHECK(revision > 0), scene INTEGER, line INTEGER,
                x INTEGER, y INTEGER, z INTEGER, home INTEGER, guild TEXT, tick INTEGER NOT NULL,
                format INTEGER NOT NULL CHECK(format = 11), payload BLOB NOT NULL,
                UNIQUE(account, slot)
            );
            CREATE TABLE IF NOT EXISTS operation_receipt (
                id TEXT NOT NULL REFERENCES character_state(id), operation TEXT NOT NULL,
                revision INTEGER NOT NULL, digest BLOB NOT NULL, PRIMARY KEY(id, operation)
            );
            CREATE TABLE IF NOT EXISTS game_clock (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1), tick INTEGER NOT NULL CHECK(tick >= 0)
            );
            CREATE TABLE IF NOT EXISTS character_buff (
                id TEXT NOT NULL REFERENCES character_state(id), serial INTEGER NOT NULL, group_id INTEGER NOT NULL,
                expires INTEGER NOT NULL, next_pulse INTEGER, interval_seconds INTEGER NOT NULL, amount INTEGER NOT NULL,
                PRIMARY KEY(id, serial)
            );
            CREATE TABLE IF NOT EXISTS character_cooldown (
                id TEXT NOT NULL REFERENCES character_state(id), group_id INTEGER NOT NULL, ready INTEGER NOT NULL,
                PRIMARY KEY(id, group_id)
            );
            """);
    }

    private SqliteDatabase OpenFresh()
    {
        var db = new SqliteDatabase(path);
        try
        {
            using (var wal = db.Prepare("PRAGMA journal_mode=WAL"))
                if (!wal.Step() || !wal.Text(0).Equals("wal", StringComparison.OrdinalIgnoreCase))
                    throw new IOException("SQLite did not enable WAL");
            db.Execute("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL");
            return db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    private SqliteDatabase Connection()
    {
        ObjectDisposedException.ThrowIf(disposed, this);
        return connection ??= OpenFresh();
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            try { connection?.Dispose(); }
            finally { connection = null; }
        }
    }

    public CharacterSnapshot? Read(ulong id)
    {
        lock (gate)
            return Read(Connection(), id);
    }

    private static CharacterSnapshot? Read(SqliteDatabase db, ulong id)
    {
        using var select = db.Prepare("""
            SELECT account, revision, payload, scene, line, x, y, z, home, guild, tick FROM character_state WHERE id=?1
            """);
        select.Bind(1, id.ToString());
        if (!select.Step()) return null;
        var blob = select.Blob(2);
        if (!select.IsNull(3) && !select.IsNull(4) && !select.IsNull(5) && !select.IsNull(6) && !select.IsNull(7))
        {
            var stored = SavedLocation.Read(SaveDocument.Parse(blob));
            int x = (int)select.Integer(5), y = (int)select.Integer(6), z = (int)select.Integer(7);
            float Float(int bits) => BitConverter.Int32BitsToSingle(bits);
            if (stored.Scene != select.Integer(3) || stored.Line != select.Integer(4) ||
                Bits(stored.X) != x || Bits(stored.Y) != y || Bits(stored.Z) != z)
                blob = SavedLocation.RelocatePlayerSave(blob, (int)select.Integer(3), (int)select.Integer(4), [Float(x), Float(y), Float(z)]);
        }
        CharacterResidence? residence = select.IsNull(8) ? null :
            new(checked((byte)select.Integer(8)), select.IsNull(9) ? null : ulong.Parse(select.Text(9)));
        return new(id, ulong.Parse(select.Text(0)), select.Integer(1), blob, residence, select.Integer(10), ReadTiming(db, id));
    }

    private static CharacterTiming ReadTiming(SqliteDatabase db, ulong id)
    {
        List<SavedBuff> buffs = [];
        using (var rows = db.Prepare("SELECT serial, group_id, expires, next_pulse, interval_seconds, amount FROM character_buff WHERE id=?1 ORDER BY serial"))
        {
            rows.Bind(1, id.ToString());
            while (rows.Step())
                buffs.Add(new(checked((ushort)rows.Integer(0)), checked((ushort)rows.Integer(1)), rows.Integer(2),
                    rows.IsNull(3) ? null : rows.Integer(3), checked((int)rows.Integer(4)), checked((int)rows.Integer(5))));
        }
        List<SavedCooldown> cooldowns = [];
        using (var rows = db.Prepare("SELECT group_id, ready FROM character_cooldown WHERE id=?1 ORDER BY group_id"))
        {
            rows.Bind(1, id.ToString());
            while (rows.Step()) cooldowns.Add(new(checked((int)rows.Integer(0)), rows.Integer(1)));
        }
        return new(buffs.ToArray(), cooldowns.ToArray());
    }

    public ulong[] Characters(ulong? account = null)
    {
        lock (gate)
        {
            using var query = Connection().Prepare(account == null
                ? "SELECT id FROM character_state ORDER BY id" : "SELECT id FROM character_state WHERE account=?1 ORDER BY slot");
            if (account != null) query.Bind(1, account.Value.ToString());
            List<ulong> ids = [];
            while (query.Step()) ids.Add(ulong.Parse(query.Text(0)));
            return ids.ToArray();
        }
    }

    public CharacterReceipt Commit(CharacterWrite write) => Commit(write, null);

    internal CharacterReceipt Commit(CharacterWrite write, Action? beforeCommit)
    {
        if (write.Id == 0 || write.Account == 0 || write.ExpectedRevision < 0 || write.OperationId == Guid.Empty ||
            write.Residence?.HomeLine == 0 || write.GameTick < 0)
            throw new ArgumentException("invalid character operation");
        var document = SaveDocument.Parse(write.Save);
        if (document.Scalar(4) is not ulong id || id != write.Id || document.Scalar(5) is not ulong owner || owner != write.Account)
            throw new InvalidDataException("character save identity mismatch");
        var location = SavedLocation.Read(document);
        byte[] digest = Digest(write);
        lock (gate)
            return Commit(Connection(), write, beforeCommit, location, digest);
    }

    private static CharacterReceipt Commit(SqliteDatabase db, CharacterWrite write, Action? beforeCommit,
        V11Location location, byte[] digest)
    {
        db.Execute("BEGIN IMMEDIATE");
        try
        {
            var previous = Read(db, write.Id);
            EnsureOwner(write, previous);
            if (FindReceipt(db, write, digest) is long replay)
            {
                db.Execute("COMMIT");
                return new(replay, true);
            }
            if ((previous?.Revision ?? 0) != write.ExpectedRevision || write.GameTick is long tick && tick < previous?.GameTick)
                throw new CharacterConflictException("character revision or clock is stale");
            long revision = checked(write.ExpectedRevision + 1);
            var slot = previous == null ? FindSlot(db, write.Account) : 0;
            WriteState(db, write, previous, revision, slot, location);
            if (write.Timing != null) WriteTiming(db, write.Id, write.Timing);
            using (var receipt = db.Prepare("INSERT INTO operation_receipt(id, operation, revision, digest) VALUES(?1, ?2, ?3, ?4)"))
            {
                receipt.Bind(1, write.Id.ToString());
                receipt.Bind(2, write.OperationId.ToString("N"));
                receipt.Bind(3, revision);
                receipt.Bind(4, digest);
                receipt.Step();
            }
            beforeCommit?.Invoke();
            if (write.GameTick is long currentTick) WriteClock(db, currentTick);
            db.Execute("COMMIT");
            return new(revision, false);
        }
        catch
        {
            try { db.Execute("ROLLBACK"); }
            catch (IOException) { }
            throw;
        }
    }

    public CheckpointBatchResult CommitCheckpoints(IReadOnlyList<CharacterCheckpoint> items, long? clockTick) =>
        CommitCheckpoints(items, clockTick, null);

    internal CheckpointBatchResult CommitCheckpoints(IReadOnlyList<CharacterCheckpoint> items, long? clockTick,
        Action<ulong>? beforeItem)
    {
        ArgumentNullException.ThrowIfNull(items);
        if (items.Count == 0 && clockTick == null) return new([], []);

        lock (gate)
        {
            var db = Connection();
            List<ulong> committed = [];
            List<CheckpointFailure> failed = [];
            db.Execute("BEGIN IMMEDIATE");
            try
            {
                foreach (var item in items)
                {
                    db.Execute("SAVEPOINT cp");
                    try
                    {
                        if (item.Id == 0 || item.Account == 0 || item.GameTick < 0 ||
                            item.Scene is < 0 or > ushort.MaxValue || item.Line is < 0 or > byte.MaxValue)
                            throw new ArgumentException("invalid character checkpoint");
                        var previous = Read(db, item.Id) ?? throw new InvalidDataException("missing character");
                        if (previous.Account != item.Account)
                            throw new CharacterConflictException("character owner changed");
                        if (item.GameTick < previous.GameTick)
                        {
                            db.Execute("RELEASE SAVEPOINT cp");
                            continue;
                        }

                        var stored = SavedLocation.Read(SaveDocument.Parse(previous.Save));
                        bool locationChanged = stored.Scene != item.Scene || stored.Line != item.Line ||
                            Bits(stored.X) != Bits(item.X) || Bits(stored.Y) != Bits(item.Y) || Bits(stored.Z) != Bits(item.Z);
                        bool timingChanged = item.Timing != null && (previous.Timing == null ||
                            !item.Timing.Buffs.SequenceEqual(previous.Timing.Buffs) ||
                            !item.Timing.Cooldowns.SequenceEqual(previous.Timing.Cooldowns));
                        if (!locationChanged && !timingChanged)
                        {
                            db.Execute("RELEASE SAVEPOINT cp");
                            continue;
                        }

                        beforeItem?.Invoke(item.Id);
                        byte[] blob = locationChanged
                            ? SavedLocation.RelocatePlayerSave(previous.Save, item.Scene, item.Line, [item.X, item.Y, item.Z])
                            : previous.Save;
                        long revision = checked(previous.Revision + 1);
                        var write = new CharacterWrite(item.Id, item.Account, previous.Revision, Guid.Empty, blob,
                            previous.Residence, item.GameTick, timingChanged ? item.Timing : null);
                        var location = new V11Location(checked((ushort)item.Scene), checked((byte)item.Line), item.X, item.Y, item.Z);
                        WriteState(db, write, previous, revision, 0, location);
                        if (timingChanged) WriteTiming(db, item.Id, item.Timing!);
                        WriteClock(db, item.GameTick);
                        db.Execute("RELEASE SAVEPOINT cp");
                        committed.Add(item.Id);
                    }
                    catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or FormatException)
                    {
                        try { db.Execute("ROLLBACK TO SAVEPOINT cp; RELEASE SAVEPOINT cp"); }
                        catch (IOException) { }
                        failed.Add(new(item.Id, ex.Message));
                    }
                }

                if (clockTick is long tick && tick >= 0) WriteClock(db, tick);
                db.Execute("COMMIT");
            }
            catch
            {
                try { db.Execute("ROLLBACK"); }
                catch (IOException) { }
                throw;
            }
            return new(committed, failed);
        }
    }

    private static void EnsureOwner(CharacterWrite write, CharacterSnapshot? previous)
    {
        if (previous != null && previous.Account != write.Account) throw new CharacterConflictException("character owner changed");
    }

    private static long? FindReceipt(SqliteDatabase db, CharacterWrite write, byte[] digest)
    {
        using var receipt = db.Prepare("SELECT revision, digest FROM operation_receipt WHERE id=?1 AND operation=?2");
        receipt.Bind(1, write.Id.ToString());
        receipt.Bind(2, write.OperationId.ToString("N"));
        if (!receipt.Step()) return null;
        if (!digest.SequenceEqual(receipt.Blob(1))) throw new CharacterConflictException("operation id already used");
        return receipt.Integer(0);
    }

    private static int FindSlot(SqliteDatabase db, ulong account)
    {
        var used = new HashSet<int>();
        using var select = db.Prepare("SELECT slot FROM character_state WHERE account=?1");
        select.Bind(1, account.ToString());
        while (select.Step()) used.Add((int)select.Integer(0));
        int available = Enumerable.Range(0, 5).FirstOrDefault(slot => !used.Contains(slot), -1);
        if (available < 0) throw new CharacterConflictException("account character limit reached");
        return available;
    }

    private static int? Bits(float? value) => value is float number ? BitConverter.SingleToInt32Bits(number) : null;

    private static void WriteTiming(SqliteDatabase db, ulong id, CharacterTiming timing)
    {
        if (timing.Buffs.Any(buff => buff.Serial == 0 || buff.Group == 0 || buff.Expires < 0 ||
                (buff.NextPulse is long next && (next < 0 || next > buff.Expires || buff.Interval <= 0))) ||
            timing.Cooldowns.Any(cooldown => cooldown.Group <= 0 || cooldown.Ready < 0))
            throw new InvalidDataException("invalid saved timing");
        var key = id.ToString();
        foreach (var table in new[] { "character_buff", "character_cooldown" })
        {
            using var clear = db.Prepare($"DELETE FROM {table} WHERE id=?1");
            clear.Bind(1, key);
            clear.Step();
        }
        foreach (var buff in timing.Buffs)
        {
            using var add = db.Prepare("INSERT INTO character_buff VALUES(?1, ?2, ?3, ?4, ?5, ?6, ?7)");
            add.Bind(1, key);
            add.Bind(2, buff.Serial);
            add.Bind(3, buff.Group);
            add.Bind(4, buff.Expires);
            if (buff.NextPulse is long pulse) add.Bind(5, pulse); else add.Null(5);
            add.Bind(6, buff.Interval);
            add.Bind(7, buff.Amount);
            add.Step();
        }
        foreach (var cooldown in timing.Cooldowns)
        {
            using var add = db.Prepare("INSERT INTO character_cooldown VALUES(?1, ?2, ?3)");
            add.Bind(1, key);
            add.Bind(2, cooldown.Group);
            add.Bind(3, cooldown.Ready);
            add.Step();
        }
    }

    private static void WriteState(SqliteDatabase db, CharacterWrite write, CharacterSnapshot? previous, long revision,
        int slot, V11Location location)
    {
        const string values = "revision=?4, scene=?5, line=?6, x=?7, y=?8, z=?9, home=?10, guild=?11, tick=?12, payload=?13";
        using var query = db.Prepare(previous == null ? """
            INSERT INTO character_state(id, account, slot, revision, scene, line, x, y, z, home, guild, tick, payload, format)
            VALUES(?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, 11)
            """ : $"UPDATE character_state SET {values} WHERE id=?1 AND account=?2 AND revision=?3");
        void Optional(int index, long? value)
        {
            if (value is long number) query.Bind(index, number);
            else query.Null(index);
        }
        query.Bind(1, write.Id.ToString());
        query.Bind(2, write.Account.ToString());
        query.Bind(3, previous?.Revision ?? slot);
        query.Bind(4, revision);
        Optional(5, location.Scene);
        Optional(6, location.Line);
        Optional(7, Bits(location.X));
        Optional(8, Bits(location.Y));
        Optional(9, Bits(location.Z));
        var residence = write.Residence ?? previous?.Residence;
        Optional(10, residence?.HomeLine ?? location.Line);
        if (residence?.Guild is ulong guild) query.Bind(11, guild.ToString());
        else query.Null(11);
        query.Bind(12, write.GameTick ?? previous?.GameTick ?? 0);
        query.Bind(13, write.Save);
        query.Step();
        if (db.Changes != 1) throw new CharacterConflictException("character revision changed");
    }

    private static byte[] Digest(CharacterWrite write)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var metadata = FormattableString.Invariant($"{write.Account}/{write.ExpectedRevision}/{write.Residence?.HomeLine}/{write.Residence?.Guild}/{write.GameTick}");
        hash.AppendData(System.Text.Encoding.ASCII.GetBytes(metadata));
        hash.AppendData([0]);
        hash.AppendData(write.Save);
        if (write.Timing != null)
            hash.AppendData(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(write.Timing));
        return hash.GetHashAndReset();
    }

    public long GameTick()
    {
        lock (gate)
        {
            using var select = Connection().Prepare("SELECT tick FROM game_clock WHERE singleton=1");
            return select.Step() ? select.Integer(0) : 0;
        }
    }

    public void Checkpoint(long tick)
    {
        lock (gate)
            WriteClock(Connection(), tick);
    }

    private static void WriteClock(SqliteDatabase db, long tick)
    {
        using var command = db.Prepare("INSERT INTO game_clock VALUES(1, ?1) ON CONFLICT(singleton) DO UPDATE SET tick=max(tick, excluded.tick)");
        command.Bind(1, tick);
        command.Step();
    }

    public void BackupTo(string destination)
    {
        destination = Path.GetFullPath(destination);
        if (File.Exists(destination)) throw new IOException("backup destination already exists");
        string temporary = $"{destination}.{Guid.NewGuid():N}.tmp";
        try
        {
            using (new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
            using (var source = OpenFresh())
            using (var target = new SqliteDatabase(temporary))
                source.BackupTo(target);
            File.Move(temporary, destination);
        }
        finally { File.Delete(temporary); }
    }
}
