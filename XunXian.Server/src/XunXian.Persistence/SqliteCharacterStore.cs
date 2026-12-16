using System.Security.Cryptography;
using Server;

namespace XunXian.Persistence;

public sealed record CharacterResidence(byte HomeLine, ulong? Guild);
public sealed record CharacterSnapshot(ulong Id, ulong Account, long Revision, byte[] Save,
    CharacterResidence? Residence = null, long GameTick = 0);
public sealed record CharacterWrite(ulong Id, ulong Account, long ExpectedRevision, Guid OperationId, byte[] Save,
    CharacterResidence? Residence = null, long? GameTick = null);
public sealed record CharacterReceipt(long Revision, bool Replayed);
public sealed class CharacterConflictException(string message) : IOException(message);

public sealed class SqliteCharacterStore
{
    private readonly string path;

    public SqliteCharacterStore(string path)
    {
        this.path = Path.GetFullPath(path);
        using var db = Open();
        using (var wal = db.Prepare("PRAGMA journal_mode=WAL"))
            if (!wal.Step() || !wal.Text(0).Equals("wal", StringComparison.OrdinalIgnoreCase))
                throw new IOException("SQLite did not enable WAL");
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
            """);
    }

    private SqliteDatabase Open()
    {
        var db = new SqliteDatabase(path);
        try
        {
            db.Execute("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL");
            return db;
        }
        catch
        {
            db.Dispose();
            throw;
        }
    }

    public CharacterSnapshot? Read(ulong id)
    {
        using var db = Open();
        return Read(db, id);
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
        return new(id, ulong.Parse(select.Text(0)), select.Integer(1), blob, residence, select.Integer(10));
    }

    public ulong[] Characters(ulong? account = null)
    {
        using var db = Open();
        using var query = db.Prepare(account == null
            ? "SELECT id FROM character_state ORDER BY id" : "SELECT id FROM character_state WHERE account=?1 ORDER BY slot");
        if (account != null) query.Bind(1, account.Value.ToString());
        List<ulong> ids = [];
        while (query.Step()) ids.Add(ulong.Parse(query.Text(0)));
        return ids.ToArray();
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
        using var db = Open();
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
        return hash.GetHashAndReset();
    }

    public long GameTick()
    {
        using var db = Open();
        using var select = db.Prepare("SELECT tick FROM game_clock WHERE singleton=1");
        return select.Step() ? select.Integer(0) : 0;
    }

    public void Checkpoint(long tick)
    {
        using var db = Open();
        WriteClock(db, tick);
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
        using (new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
        using var source = Open();
        using var target = new SqliteDatabase(destination);
        source.BackupTo(target);
    }
}
