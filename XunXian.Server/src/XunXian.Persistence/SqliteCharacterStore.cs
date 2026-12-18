using System.Security.Cryptography;
using System.Text.Json.Serialization;
using Server;

namespace XunXian.Persistence;

public sealed record CharacterResidence(byte HomeLine, ulong? Guild);
public sealed record SavedBuff(ushort Serial, ushort Group, long Expires, long? NextPulse = null, int Interval = 0, int Amount = 0);
public sealed record SavedCooldown(int Group, long Ready);
public sealed record SavedShield(ushort Group, int Remaining, long ExpiresAtMs);
public sealed record CharacterTiming(SavedBuff[] Buffs, SavedCooldown[] Cooldowns,
    [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] SavedShield[]? Shields = null);
public sealed record CombatVitalsCheckpoint(int Health, int Mana, int Rage, int Stamina);
public sealed record CharacterSnapshot(ulong Id, ulong Account, long Revision, byte[] Save,
    CharacterResidence? Residence = null, long GameTick = 0, CharacterTiming? Timing = null,
    CharacterQuests? Quests = null, CharacterInventory? Inventory = null,
    CharacterProfile? Profile = null, CharacterSkills? Skills = null);
public sealed record CharacterWrite(ulong Id, ulong Account, long ExpectedRevision, Guid OperationId, byte[] Save,
    CharacterResidence? Residence = null, long? GameTick = null, CharacterTiming? Timing = null,
    CharacterQuests? Quests = null, CharacterInventory? Inventory = null,
    CharacterProfile? Profile = null, CharacterSkills? Skills = null);
public sealed record CharacterReceipt(long Revision, bool Replayed);
public sealed record CharacterCheckpoint(
    ulong Id, ulong Account, int Scene, int Line,
    float X, float Y, float Z,
    CharacterTiming? Timing, long GameTick, SavedQuestUnit[]? ActiveQuests = null)
{
    public CombatVitalsCheckpoint? Vitals { get; init; }
}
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
                name_gbk BLOB, name_utf8 TEXT, model INTEGER, level INTEGER, career INTEGER,
                money INTEGER, experience INTEGER, dead_area INTEGER,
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
            CREATE TABLE IF NOT EXISTS character_quest_flag (
                id TEXT NOT NULL REFERENCES character_state(id),
                quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 0 AND 12799),
                status INTEGER NOT NULL CHECK(status BETWEEN 1 AND 3),
                PRIMARY KEY(id, quest_id)
            );
            CREATE TABLE IF NOT EXISTS character_quest_active (
                id TEXT NOT NULL REFERENCES character_state(id),
                quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 1 AND 12799),
                only_id TEXT NOT NULL,
                flags INTEGER NOT NULL CHECK(flags BETWEEN 0 AND 255),
                timeout INTEGER NOT NULL CHECK(timeout BETWEEN 0 AND 255),
                progress_0 INTEGER NOT NULL CHECK(progress_0 BETWEEN 0 AND 65535),
                progress_1 INTEGER NOT NULL CHECK(progress_1 BETWEEN 0 AND 65535),
                progress_2 INTEGER NOT NULL CHECK(progress_2 BETWEEN 0 AND 65535),
                progress_3 INTEGER NOT NULL CHECK(progress_3 BETWEEN 0 AND 65535),
                PRIMARY KEY(id, quest_id),
                UNIQUE(id, only_id)
            );
            CREATE TABLE IF NOT EXISTS character_item (
                id TEXT NOT NULL REFERENCES character_state(id),
                item_id TEXT NOT NULL,
                template_id INTEGER NOT NULL CHECK(template_id BETWEEN 0 AND 65535),
                position INTEGER NOT NULL CHECK(position BETWEEN -65536 AND 65535),
                quantity INTEGER NOT NULL CHECK(quantity BETWEEN 0 AND 65535),
                wear INTEGER NOT NULL CHECK(wear BETWEEN 0 AND 65535),
                max_wear INTEGER NOT NULL CHECK(max_wear BETWEEN 0 AND 65535),
                flags INTEGER NOT NULL CHECK(flags BETWEEN 0 AND 255),
                created_at INTEGER NOT NULL CHECK(created_at >= 0),
                raw BLOB NOT NULL CHECK(length(raw) = 140),
                PRIMARY KEY(id, item_id),
                UNIQUE(id, position)
            );
            CREATE INDEX IF NOT EXISTS idx_character_item_template ON character_item(template_id);
            CREATE TABLE IF NOT EXISTS character_bag_capacity (
                id TEXT NOT NULL REFERENCES character_state(id),
                box INTEGER NOT NULL CHECK(box BETWEEN 0 AND 255),
                capacity INTEGER NOT NULL CHECK(capacity BETWEEN 0 AND 255),
                PRIMARY KEY(id, box)
            );
            CREATE TABLE IF NOT EXISTS character_attribute (
                id TEXT NOT NULL REFERENCES character_state(id),
                attr_id INTEGER NOT NULL CHECK(attr_id >= 0),
                value INTEGER NOT NULL,
                PRIMARY KEY(id, attr_id)
            );
            CREATE TABLE IF NOT EXISTS character_flag (
                id TEXT NOT NULL REFERENCES character_state(id),
                flag_id INTEGER NOT NULL CHECK(flag_id >= 0),
                PRIMARY KEY(id, flag_id)
            );
            CREATE TABLE IF NOT EXISTS character_skill (
                id TEXT NOT NULL REFERENCES character_state(id),
                skill_id INTEGER NOT NULL CHECK(skill_id BETWEEN 1 AND 65535),
                rank INTEGER NOT NULL CHECK(rank BETWEEN 0 AND 255),
                raw BLOB NOT NULL CHECK(length(raw) = 6),
                PRIMARY KEY(id, skill_id)
            );
            CREATE TABLE IF NOT EXISTS character_shortcut (
                id TEXT NOT NULL REFERENCES character_state(id),
                slot INTEGER NOT NULL CHECK(slot >= 0),
                kind INTEGER NOT NULL,
                action INTEGER NOT NULL,
                PRIMARY KEY(id, slot)
            );
            CREATE TABLE IF NOT EXISTS character_summon_auto (
                id TEXT NOT NULL REFERENCES character_state(id),
                slot INTEGER NOT NULL CHECK(slot >= 0),
                skill_id INTEGER NOT NULL CHECK(skill_id BETWEEN 0 AND 65535),
                PRIMARY KEY(id, slot)
            );
            """);

        Migrate(db, 1, static (database, id, payload) =>
        {
            var baseSave = QuestSaveCodec.StripOrKeep(payload, out var quests);
            if (quests == null) return null;
            QuestSaveCodec.Validate(quests);
            WriteQuests(database, id, null, quests);
            return baseSave;
        });
        Migrate(db, 2, static (database, id, payload) =>
        {
            var document = SaveDocument.Parse(payload);
            if (!InventorySaveCodec.HasInventoryProperties(document)) return null;
            var inventory = InventorySaveCodec.Read(document);
            InventorySaveCodec.Validate(inventory);
            WriteInventory(database, ulong.Parse(id), null, inventory);
            return InventorySaveCodec.Strip(document);
        });
        Migrate(db, 3, static (database, id, payload) =>
        {
            var document = SaveDocument.Parse(payload);
            if (!ProfileSaveCodec.HasProfileProperties(document)) return null;
            var profile = ProfileSaveCodec.Read(document);
            ProfileSaveCodec.Validate(profile);
            WriteProfile(database, ulong.Parse(id), null, profile);
            return ProfileSaveCodec.Strip(document);
        }, EnsureCharacterStateColumns);
        Migrate(db, 4, static (database, id, payload) =>
        {
            var document = SaveDocument.Parse(payload);
            if (!SkillSaveCodec.HasSkillProperties(document)) return null;
            var skills = SkillSaveCodec.Read(document);
            SkillSaveCodec.Validate(skills);
            WriteSkills(database, ulong.Parse(id), null, skills);
            return SkillSaveCodec.Strip(document);
        });
        Migrate(db, 5, null, static database => database.Execute("""
            CREATE TABLE IF NOT EXISTS character_shield (
                id TEXT NOT NULL REFERENCES character_state(id),
                group_id INTEGER NOT NULL CHECK(group_id BETWEEN 1 AND 65535),
                remaining INTEGER NOT NULL CHECK(remaining >= 0),
                expires_at_ms INTEGER NOT NULL CHECK(expires_at_ms >= 0),
                PRIMARY KEY(id, group_id)
            );
            """));
    }

    private static void EnsureCharacterStateColumns(SqliteDatabase db)
    {
        HashSet<string> existing = new(StringComparer.OrdinalIgnoreCase);
        using (var columns = db.Prepare("PRAGMA table_info(character_state)"))
            while (columns.Step()) existing.Add(columns.Text(1));

        (string Name, string Type)[] required =
        [
            ("name_gbk", "BLOB"), ("name_utf8", "TEXT"), ("model", "INTEGER"), ("level", "INTEGER"),
            ("career", "INTEGER"), ("money", "INTEGER"), ("experience", "INTEGER"), ("dead_area", "INTEGER")
        ];
        foreach (var (name, type) in required)
            if (!existing.Contains(name)) db.Execute($"ALTER TABLE character_state ADD COLUMN {name} {type}");
    }

    private static void Migrate(SqliteDatabase db, int targetVersion,
        Func<SqliteDatabase, string, byte[], byte[]?>? migratePayload, Action<SqliteDatabase>? prepare = null)
    {
        if (SchemaVersion(db) >= targetVersion) return;
        db.Execute("BEGIN IMMEDIATE");
        try
        {
            if (SchemaVersion(db) < targetVersion)
            {
                prepare?.Invoke(db);
                if (migratePayload != null)
                {
                    List<(string Id, byte[] Payload)> characters = [];
                    using (var rows = db.Prepare("SELECT id, payload FROM character_state"))
                        while (rows.Step()) characters.Add((rows.Text(0), rows.Blob(1)));

                    foreach (var (id, payload) in characters)
                    {
                        var baseSave = migratePayload(db, id, payload);
                        if (baseSave == null) continue;
                        using var update = db.Prepare("UPDATE character_state SET payload=?2 WHERE id=?1");
                        update.Bind(1, id);
                        update.Bind(2, baseSave);
                        update.Step();
                    }
                }
                db.Execute(FormattableString.Invariant($"PRAGMA user_version = {targetVersion}"));
            }
            db.Execute("COMMIT");
        }
        catch
        {
            try { db.Execute("ROLLBACK"); }
            catch (IOException) { }
            throw;
        }
    }

    private static long SchemaVersion(SqliteDatabase db)
    {
        using var version = db.Prepare("PRAGMA user_version");
        return version.Step() ? version.Integer(0) : throw new IOException("SQLite did not report user_version");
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

    public byte[]? ExportV11(ulong id)
    {
        lock (gate)
        {
            var snapshot = Read(Connection(), id);
            return snapshot == null ? null : MaterializeV11(snapshot);
        }
    }

    public static byte[] MaterializeV11(CharacterSnapshot snapshot)
    {
        var blob = snapshot.Save;
        if (snapshot.Profile != null) blob = ProfileSaveCodec.AppendTo(blob, snapshot.Profile);
        if (snapshot.Quests != null) blob = QuestSaveCodec.AppendTo(blob, snapshot.Quests);
        if (snapshot.Inventory != null) blob = InventorySaveCodec.AppendTo(blob, snapshot.Inventory);
        if (snapshot.Skills != null) blob = SkillSaveCodec.AppendTo(blob, snapshot.Skills);
        return blob;
    }

    public static bool MatchesV11(CharacterSnapshot snapshot, byte[] candidateV11)
    {
        var document = SaveDocument.Parse(candidateV11);
        var candidateQuests = QuestSaveCodec.Read(document);
        var candidateInventory = InventorySaveCodec.Read(document);
        var candidateBase = StripStructuredProperties(document);
        return snapshot.Save.SequenceEqual(candidateBase) &&
            (snapshot.Profile ?? CharacterProfile.Empty).ValueEquals(ProfileSaveCodec.Read(document)) &&
            (snapshot.Quests ?? CharacterQuests.Empty).ValueEquals(candidateQuests) &&
            (snapshot.Inventory ?? CharacterInventory.Empty).ValueEquals(candidateInventory) &&
            (snapshot.Skills ?? CharacterSkills.Empty).ValueEquals(SkillSaveCodec.Read(document));
    }

    private static byte[] StripStructuredProperties(SaveDocument document) =>
        document.WithoutProperties(ProfileSaveCodec.NameProperty, ProfileSaveCodec.AttributesProperty,
            ProfileSaveCodec.FlagsProperty, ProfileSaveCodec.DeadAreaProperty,
            QuestSaveCodec.FlagProperty, QuestSaveCodec.ListProperty,
            InventorySaveCodec.ItemsProperty, InventorySaveCodec.CapacitiesProperty,
            SkillSaveCodec.SkillsProperty, SkillSaveCodec.ShortcutKindsProperty, SkillSaveCodec.ShortcutActionsProperty,
            SkillSaveCodec.SummonAutoProperty);

    private static CharacterSnapshot? Read(SqliteDatabase db, ulong id)
    {
        using var select = db.Prepare("""
            SELECT account, revision, payload, scene, line, x, y, z, home, guild, tick,
                name_gbk, name_utf8, model, level, career, money, experience, dead_area
            FROM character_state WHERE id=?1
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
        int? Core(int column) => select.IsNull(column) ? null : checked((int)select.Integer(column));
        var profile = ReadProfile(db, id, select.IsNull(11) ? null : select.Blob(11),
            select.IsNull(12) ? null : select.Text(12), Core(13), Core(14), Core(15), Core(16), Core(17),
            select.IsNull(18) ? null : checked((ushort)select.Integer(18)));
        return new(id, ulong.Parse(select.Text(0)), select.Integer(1), blob, residence, select.Integer(10),
            ReadTiming(db, id), ReadQuests(db, id.ToString()), ReadInventory(db, id), profile, ReadSkills(db, id));
    }

    private static CharacterProfile ReadProfile(SqliteDatabase db, ulong id, byte[]? nameGbk, string? nameUtf8,
        int? model, int? level, int? career, int? money, int? experience, ushort? deadArea)
    {
        string key = id.ToString();
        Dictionary<int, int> attributes = [];
        using (var rows = db.Prepare("SELECT attr_id, value FROM character_attribute WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step()) attributes.Add(checked((int)rows.Integer(0)), checked((int)rows.Integer(1)));
        }
        if (model is int modelValue) attributes[PlayerAttributeIds.Model] = modelValue;
        if (level is int levelValue) attributes[PlayerAttributeIds.Level] = levelValue;
        if (career is int careerValue) attributes[PlayerAttributeIds.Career] = careerValue;
        if (money is int moneyValue) attributes[PlayerAttributeIds.Money] = moneyValue;
        if (experience is int experienceValue) attributes[PlayerAttributeIds.Experience] = experienceValue;

        HashSet<int> flags = [];
        using (var rows = db.Prepare("SELECT flag_id FROM character_flag WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step()) flags.Add(checked((int)rows.Integer(0)));
        }
        return new(nameGbk, nameUtf8, deadArea, attributes, flags);
    }

    private static CharacterSkills ReadSkills(SqliteDatabase db, ulong id)
    {
        string key = id.ToString();
        Dictionary<ushort, SavedSkillRow> skills = [];
        using (var rows = db.Prepare("SELECT skill_id, rank, raw FROM character_skill WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step())
            {
                ushort skillId = checked((ushort)rows.Integer(0));
                skills.Add(skillId, new(skillId, checked((byte)rows.Integer(1)), rows.Blob(2)));
            }
        }

        Dictionary<int, SavedShortcutRow> shortcuts = [];
        using (var rows = db.Prepare("SELECT slot, kind, action FROM character_shortcut WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step())
            {
                int slot = checked((int)rows.Integer(0));
                shortcuts.Add(slot, new(slot, checked((int)rows.Integer(1)), checked((int)rows.Integer(2))));
            }
        }

        Dictionary<int, ushort> summonAuto = [];
        using (var rows = db.Prepare("SELECT slot, skill_id FROM character_summon_auto WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step()) summonAuto.Add(checked((int)rows.Integer(0)), checked((ushort)rows.Integer(1)));
        }
        return new(skills, shortcuts, summonAuto);
    }

    private static void WriteProfile(SqliteDatabase db, ulong id, CharacterProfile? previous, CharacterProfile next)
    {
        string key = id.ToString();
        using (var update = db.Prepare("""
            UPDATE character_state SET name_gbk=?2, name_utf8=?3, model=?4, level=?5, career=?6,
                money=?7, experience=?8, dead_area=?9 WHERE id=?1
            """))
        {
            void Optional(int index, long? value)
            {
                if (value is long number) update.Bind(index, number);
                else update.Null(index);
            }
            update.Bind(1, key);
            if (next.NameGbk is byte[] nameGbk) update.Bind(2, nameGbk); else update.Null(2);
            var nameUtf8 = next.NameUtf8 ?? (next.NameGbk != null ? ProfileSaveCodec.DecodeNameUtf8(next.NameGbk) : null);
            if (nameUtf8 != null) update.Bind(3, nameUtf8); else update.Null(3);
            Optional(4, next.Model);
            Optional(5, next.Level);
            Optional(6, next.Career);
            Optional(7, next.Money);
            Optional(8, next.Experience);
            Optional(9, next.DeadArea);
            update.Step();
        }

        var old = previous ?? CharacterProfile.Empty;
        foreach (int attrId in old.Attributes.Keys)
        {
            if (ProfileSaveCodec.IsCoreAttribute(attrId) || next.Attributes.ContainsKey(attrId)) continue;
            DeleteStructuredRow(db, "DELETE FROM character_attribute WHERE id=?1 AND attr_id=?2", key, attrId);
        }
        foreach (var (attrId, value) in next.Attributes)
        {
            if (ProfileSaveCodec.IsCoreAttribute(attrId) ||
                old.Attributes.TryGetValue(attrId, out int oldValue) && oldValue == value) continue;
            UpsertAttribute(db, key, attrId, value);
        }
        foreach (int flagId in old.Flags)
        {
            if (next.Flags.Contains(flagId)) continue;
            DeleteStructuredRow(db, "DELETE FROM character_flag WHERE id=?1 AND flag_id=?2", key, flagId);
        }
        foreach (int flagId in next.Flags)
        {
            if (old.Flags.Contains(flagId)) continue;
            using var insert = db.Prepare("INSERT OR IGNORE INTO character_flag(id, flag_id) VALUES(?1, ?2)");
            insert.Bind(1, key);
            insert.Bind(2, flagId);
            insert.Step();
        }
    }

    private static void WriteSkills(SqliteDatabase db, ulong id, CharacterSkills? previous, CharacterSkills next)
    {
        string key = id.ToString();
        var old = previous ?? CharacterSkills.Empty;
        foreach (ushort skillId in old.Skills.Keys)
        {
            if (next.Skills.ContainsKey(skillId)) continue;
            DeleteStructuredRow(db, "DELETE FROM character_skill WHERE id=?1 AND skill_id=?2", key, skillId);
        }
        foreach (var (skillId, row) in next.Skills)
        {
            if (old.Skills.TryGetValue(skillId, out var oldRow) && SkillSaveCodec.SameSkill(oldRow, row)) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_skill(id, skill_id, rank, raw) VALUES(?1, ?2, ?3, ?4)
                ON CONFLICT(id, skill_id) DO UPDATE SET rank=excluded.rank, raw=excluded.raw
                """);
            upsert.Bind(1, key);
            upsert.Bind(2, skillId);
            upsert.Bind(3, row.Rank);
            upsert.Bind(4, SkillSaveCodec.ProjectRaw(row));
            upsert.Step();
        }

        foreach (int slot in old.Shortcuts.Keys)
        {
            if (next.Shortcuts.ContainsKey(slot)) continue;
            DeleteStructuredRow(db, "DELETE FROM character_shortcut WHERE id=?1 AND slot=?2", key, slot);
        }
        foreach (var (slot, row) in next.Shortcuts)
        {
            if (old.Shortcuts.TryGetValue(slot, out var oldRow) && oldRow == row) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_shortcut(id, slot, kind, action) VALUES(?1, ?2, ?3, ?4)
                ON CONFLICT(id, slot) DO UPDATE SET kind=excluded.kind, action=excluded.action
                """);
            upsert.Bind(1, key);
            upsert.Bind(2, slot);
            upsert.Bind(3, row.Kind);
            upsert.Bind(4, row.Action);
            upsert.Step();
        }

        foreach (int slot in old.SummonAuto.Keys)
        {
            if (next.SummonAuto.ContainsKey(slot)) continue;
            DeleteStructuredRow(db, "DELETE FROM character_summon_auto WHERE id=?1 AND slot=?2", key, slot);
        }
        foreach (var (slot, skillId) in next.SummonAuto)
        {
            if (old.SummonAuto.TryGetValue(slot, out ushort oldSkillId) && oldSkillId == skillId) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_summon_auto(id, slot, skill_id) VALUES(?1, ?2, ?3)
                ON CONFLICT(id, slot) DO UPDATE SET skill_id=excluded.skill_id
                """);
            upsert.Bind(1, key);
            upsert.Bind(2, slot);
            upsert.Bind(3, skillId);
            upsert.Step();
        }
    }

    private static void DeleteStructuredRow(SqliteDatabase db, string sql, string key, int rowId)
    {
        using var delete = db.Prepare(sql);
        delete.Bind(1, key);
        delete.Bind(2, rowId);
        delete.Step();
    }

    private static void UpsertAttribute(SqliteDatabase db, string key, int attrId, int value)
    {
        using var upsert = db.Prepare("""
            INSERT INTO character_attribute(id, attr_id, value) VALUES(?1, ?2, ?3)
            ON CONFLICT(id, attr_id) DO UPDATE SET value=excluded.value
            """);
        upsert.Bind(1, key);
        upsert.Bind(2, attrId);
        upsert.Bind(3, value);
        upsert.Step();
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
        List<SavedShield> shields = [];
        using (var rows = db.Prepare("SELECT group_id, remaining, expires_at_ms FROM character_shield WHERE id=?1 ORDER BY group_id"))
        {
            rows.Bind(1, id.ToString());
            while (rows.Step()) shields.Add(new(checked((ushort)rows.Integer(0)), checked((int)rows.Integer(1)), rows.Integer(2)));
        }
        return new(buffs.ToArray(), cooldowns.ToArray(), shields.Count == 0 ? null : shields.ToArray());
    }

    private static CharacterQuests ReadQuests(SqliteDatabase db, string id)
    {
        Dictionary<ushort, byte> flags = [];
        using (var rows = db.Prepare("SELECT quest_id, status FROM character_quest_flag WHERE id=?1"))
        {
            rows.Bind(1, id);
            while (rows.Step()) flags.Add(checked((ushort)rows.Integer(0)), checked((byte)rows.Integer(1)));
        }

        Dictionary<ushort, SavedQuestUnit> active = [];
        using (var rows = db.Prepare("""
            SELECT quest_id, only_id, flags, timeout, progress_0, progress_1, progress_2, progress_3
            FROM character_quest_active WHERE id=?1
            """))
        {
            rows.Bind(1, id);
            while (rows.Step())
            {
                ushort questId = checked((ushort)rows.Integer(0));
                active.Add(questId, new(checked((byte)rows.Integer(2)), checked((byte)rows.Integer(3)),
                    questId, ulong.Parse(rows.Text(1)),
                    [checked((ushort)rows.Integer(4)), checked((ushort)rows.Integer(5)),
                     checked((ushort)rows.Integer(6)), checked((ushort)rows.Integer(7))]));
            }
        }
        return new(flags, active);
    }

    private static void WriteQuests(SqliteDatabase db, string id, CharacterQuests? previous, CharacterQuests quests)
    {
        if (previous != null)
        {
            foreach (var questId in previous.Flags.Keys)
            {
                if (quests.Flags.ContainsKey(questId)) continue;
                using var delete = db.Prepare("DELETE FROM character_quest_flag WHERE id=?1 AND quest_id=?2");
                delete.Bind(1, id);
                delete.Bind(2, questId);
                delete.Step();
            }

            var newOwners = quests.Active.Values.ToDictionary(unit => unit.OnlyId, unit => unit.QuestId);
            foreach (var (questId, unit) in previous.Active)
            {
                if (quests.Active.ContainsKey(questId) &&
                    (!newOwners.TryGetValue(unit.OnlyId, out var owner) || owner == questId)) continue;
                using var delete = db.Prepare("DELETE FROM character_quest_active WHERE id=?1 AND quest_id=?2");
                delete.Bind(1, id);
                delete.Bind(2, questId);
                delete.Step();
            }
        }

        foreach (var (questId, status) in quests.Flags)
        {
            if (previous?.StatusOf(questId) == status) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_quest_flag(id, quest_id, status) VALUES(?1, ?2, ?3)
                ON CONFLICT(id, quest_id) DO UPDATE SET status=excluded.status
                """);
            upsert.Bind(1, id);
            upsert.Bind(2, questId);
            upsert.Bind(3, status);
            upsert.Step();
        }

        foreach (var (questId, unit) in quests.Active)
        {
            if (previous != null && previous.Active.TryGetValue(questId, out var oldUnit) &&
                QuestSaveCodec.SameUnit(oldUnit, unit)) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_quest_active(id, quest_id, flags, timeout, progress_0, progress_1, progress_2, progress_3, only_id)
                VALUES(?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
                ON CONFLICT(id, quest_id) DO UPDATE SET flags=excluded.flags, timeout=excluded.timeout,
                    progress_0=excluded.progress_0, progress_1=excluded.progress_1, progress_2=excluded.progress_2,
                    progress_3=excluded.progress_3, only_id=excluded.only_id
                """);
            BindQuestFields(upsert, id, unit);
            upsert.Bind(9, unit.OnlyId.ToString());
            upsert.Step();
        }
    }

    private static CharacterInventory ReadInventory(SqliteDatabase db, ulong id)
    {
        string key = id.ToString();
        Dictionary<ulong, SavedItemRow> items = [];
        using (var rows = db.Prepare("""
            SELECT item_id, template_id, position, wear, max_wear, quantity, flags, created_at, raw
            FROM character_item WHERE id=?1
            """))
        {
            rows.Bind(1, key);
            while (rows.Step())
            {
                ulong itemId = ulong.Parse(rows.Text(0));
                items.Add(itemId, new(itemId, checked((ushort)rows.Integer(1)), checked((ushort)rows.Integer(2)),
                    checked((ushort)rows.Integer(3)), checked((ushort)rows.Integer(4)), checked((ushort)rows.Integer(5)),
                    checked((byte)rows.Integer(6)), checked((uint)rows.Integer(7)), rows.Blob(8)));
            }
        }

        Dictionary<int, int> capacities = [];
        using (var rows = db.Prepare("SELECT box, capacity FROM character_bag_capacity WHERE id=?1"))
        {
            rows.Bind(1, key);
            while (rows.Step()) capacities.Add(checked((int)rows.Integer(0)), checked((int)rows.Integer(1)));
        }
        return new(items, capacities);
    }

    private static void WriteInventory(SqliteDatabase db, ulong id, CharacterInventory? previous, CharacterInventory next)
    {
        string key = id.ToString();
        var prevItems = (previous ?? CharacterInventory.Empty).Items;
        foreach (var itemId in prevItems.Keys)
        {
            if (next.Items.ContainsKey(itemId)) continue;
            using var delete = db.Prepare("DELETE FROM character_item WHERE id=?1 AND item_id=?2");
            delete.Bind(1, key);
            delete.Bind(2, itemId.ToString());
            delete.Step();
        }

        int temporaryPosition = 0;
        foreach (var item in next.Items.Values)
        {
            if (!prevItems.TryGetValue(item.Id, out var oldItem) || oldItem.Position == item.Position) continue;
            using var move = db.Prepare("UPDATE character_item SET position=?3 WHERE id=?1 AND item_id=?2");
            move.Bind(1, key);
            move.Bind(2, item.Id.ToString());
            move.Bind(3, --temporaryPosition);
            move.Step();
        }

        foreach (var item in next.Items.Values)
        {
            bool exists = prevItems.TryGetValue(item.Id, out var oldItem);
            if (oldItem != null && InventorySaveCodec.SameItem(oldItem, item)) continue;
            using var write = db.Prepare(exists ? """
                UPDATE character_item SET template_id=?3, position=?4, quantity=?5, wear=?6, max_wear=?7,
                    flags=?8, created_at=?9, raw=?10 WHERE id=?1 AND item_id=?2
                """ : """
                INSERT INTO character_item(id, item_id, template_id, position, quantity, wear, max_wear, flags, created_at, raw)
                VALUES(?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
                """);
            write.Bind(1, key);
            write.Bind(2, item.Id.ToString());
            write.Bind(3, item.Template);
            write.Bind(4, item.Position);
            write.Bind(5, item.Quantity);
            write.Bind(6, item.Wear);
            write.Bind(7, item.MaxWear);
            write.Bind(8, item.Flags);
            write.Bind(9, item.CreatedAt);
            write.Bind(10, InventorySaveCodec.ProjectRaw(item));
            write.Step();
        }

        var prevCapacities = (previous ?? CharacterInventory.Empty).Capacities;
        foreach (var box in prevCapacities.Keys)
        {
            if (next.Capacities.ContainsKey(box)) continue;
            using var delete = db.Prepare("DELETE FROM character_bag_capacity WHERE id=?1 AND box=?2");
            delete.Bind(1, key);
            delete.Bind(2, box);
            delete.Step();
        }

        foreach (var (box, capacity) in next.Capacities)
        {
            if (prevCapacities.TryGetValue(box, out int oldCapacity) && oldCapacity == capacity) continue;
            using var upsert = db.Prepare("""
                INSERT INTO character_bag_capacity(id, box, capacity) VALUES(?1, ?2, ?3)
                ON CONFLICT(id, box) DO UPDATE SET capacity=excluded.capacity
                """);
            upsert.Bind(1, key);
            upsert.Bind(2, box);
            upsert.Bind(3, capacity);
            upsert.Step();
        }
    }

    private static List<SavedQuestUnit> CheckpointQuestUpdates(CharacterQuests? previous, SavedQuestUnit[]? checkpoint)
    {
        List<SavedQuestUnit> updates = [];
        if (previous == null || checkpoint == null) return updates;
        foreach (var unit in checkpoint)
        {
            if (!previous.Active.TryGetValue(unit.QuestId, out var stored) || unit.OnlyId != stored.OnlyId) continue;
            if (unit.Progress is not { Length: 4 }) throw new InvalidDataException("QUEST_PROGRESS");
            if (!QuestSaveCodec.SameUnit(stored, unit)) updates.Add(unit);
        }
        return updates;
    }

    private static void UpdateQuestCheckpoint(SqliteDatabase db, string id, SavedQuestUnit unit)
    {
        using var update = db.Prepare("""
            UPDATE character_quest_active SET flags=?3, timeout=?4, progress_0=?5, progress_1=?6, progress_2=?7, progress_3=?8
            WHERE id=?1 AND quest_id=?2
            """);
        BindQuestFields(update, id, unit);
        update.Step();
    }

    private static void BindQuestFields(SqliteDatabase.Statement statement, string id, SavedQuestUnit unit)
    {
        statement.Bind(1, id);
        statement.Bind(2, unit.QuestId);
        statement.Bind(3, unit.Flags);
        statement.Bind(4, unit.Timeout);
        for (int slot = 0; slot < 4; slot++) statement.Bind(5 + slot, unit.Progress[slot]);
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
        bool saveHasQuests = QuestSaveCodec.HasQuestProperties(document);
        bool saveHasInventory = InventorySaveCodec.HasInventoryProperties(document);
        bool saveHasProfile = ProfileSaveCodec.HasProfileProperties(document);
        bool saveHasSkills = SkillSaveCodec.HasSkillProperties(document);
        var effectiveQuests = write.Quests ?? (saveHasQuests ? QuestSaveCodec.Read(document) : null);
        var effectiveInventory = write.Inventory ?? (saveHasInventory ? InventorySaveCodec.Read(document) : null);
        var effectiveProfile = write.Profile ?? (saveHasProfile ? ProfileSaveCodec.Read(document) : null);
        var effectiveSkills = write.Skills ?? (saveHasSkills ? SkillSaveCodec.Read(document) : null);
        byte[] baseSave = saveHasQuests || saveHasInventory || saveHasProfile || saveHasSkills
            ? StripStructuredProperties(document) : write.Save;
        if (effectiveQuests != null) QuestSaveCodec.Validate(effectiveQuests);
        if (effectiveInventory != null) InventorySaveCodec.Validate(effectiveInventory);
        if (effectiveProfile != null) ProfileSaveCodec.Validate(effectiveProfile);
        if (effectiveSkills != null) SkillSaveCodec.Validate(effectiveSkills);
        byte[] digest = Digest(write, baseSave, effectiveQuests, effectiveInventory, effectiveProfile, effectiveSkills);
        List<byte[]> legacyDigests = [];
        if (write.Profile == null && write.Skills == null)
        {
            if (saveHasProfile || saveHasSkills)
            {
                var schema2Save = saveHasQuests || saveHasInventory
                    ? document.WithoutProperties(QuestSaveCodec.FlagProperty, QuestSaveCodec.ListProperty,
                        InventorySaveCodec.ItemsProperty, InventorySaveCodec.CapacitiesProperty)
                    : write.Save;
                legacyDigests.Add(Digest(write, schema2Save, effectiveQuests, effectiveInventory));
            }
            if (saveHasInventory && write.Inventory == null)
                legacyDigests.Add(Digest(write, saveHasQuests ? QuestSaveCodec.Strip(document) : write.Save, effectiveQuests, null));
            if (saveHasQuests && write.Quests == null && write.Inventory == null)
                legacyDigests.Add(Digest(write, write.Save, null, null));
        }
        lock (gate)
            return Commit(Connection(), write with
            {
                Save = baseSave, Quests = effectiveQuests, Inventory = effectiveInventory,
                Profile = effectiveProfile, Skills = effectiveSkills
            }, beforeCommit, location, digest, legacyDigests);
    }

    private static CharacterReceipt Commit(SqliteDatabase db, CharacterWrite write, Action? beforeCommit,
        V11Location location, byte[] digest, IReadOnlyList<byte[]> legacyDigests)
    {
        db.Execute("BEGIN IMMEDIATE");
        try
        {
            var previous = Read(db, write.Id);
            EnsureOwner(write, previous);
            if (FindReceipt(db, write, digest, legacyDigests) is long replay)
            {
                db.Execute("COMMIT");
                return new(replay, true);
            }
            if ((previous?.Revision ?? 0) != write.ExpectedRevision || write.GameTick is long tick && tick < previous?.GameTick)
                throw new CharacterConflictException("character revision or clock is stale");
            long revision = checked(write.ExpectedRevision + 1);
            var slot = previous == null ? FindSlot(db, write.Account) : 0;
            WriteState(db, write, previous, revision, slot, location);
            if (write.Profile != null) WriteProfile(db, write.Id, previous?.Profile, write.Profile);
            if (write.Quests != null) WriteQuests(db, write.Id.ToString(), previous?.Quests, write.Quests);
            if (write.Inventory != null) WriteInventory(db, write.Id, previous?.Inventory, write.Inventory);
            if (write.Skills != null) WriteSkills(db, write.Id, previous?.Skills, write.Skills);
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
                            !item.Timing.Cooldowns.SequenceEqual(previous.Timing.Cooldowns) ||
                            !(item.Timing.Shields ?? []).OrderBy(shield => shield.Group).SequenceEqual(previous.Timing.Shields ?? []));
                        var questUpdates = CheckpointQuestUpdates(previous.Quests, item.ActiveQuests);
                        var vitalUpdates = CheckpointVitalUpdates(previous.Profile, item.Vitals);
                        if (!locationChanged && !timingChanged && questUpdates.Count == 0 && vitalUpdates.Count == 0)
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
                        WriteState(db, write, previous, revision, 0, location, updatePayload: locationChanged);
                        foreach (var (attribute, value) in vitalUpdates) UpsertAttribute(db, item.Id.ToString(), attribute, value);
                        if (timingChanged) WriteTiming(db, item.Id, item.Timing!);
                        foreach (var unit in questUpdates) UpdateQuestCheckpoint(db, item.Id.ToString(), unit);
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

    private static List<(int Attribute, int Value)> CheckpointVitalUpdates(CharacterProfile? previous, CombatVitalsCheckpoint? vitals)
    {
        List<(int, int)> updates = [];
        if (vitals == null) return updates;
        var attributes = (previous ?? CharacterProfile.Empty).Attributes;
        void AddIfChanged(int attribute, int value)
        {
            if (!attributes.TryGetValue(attribute, out int saved) || saved != value) updates.Add((attribute, value));
        }
        AddIfChanged(PlayerAttributeIds.Health, vitals.Health);
        AddIfChanged(PlayerAttributeIds.Mana, vitals.Mana);
        AddIfChanged(PlayerAttributeIds.Rage, vitals.Rage);
        AddIfChanged(PlayerAttributeIds.CurrentStamina, vitals.Stamina);
        return updates;
    }

    private static void EnsureOwner(CharacterWrite write, CharacterSnapshot? previous)
    {
        if (previous != null && previous.Account != write.Account) throw new CharacterConflictException("character owner changed");
    }

    private static long? FindReceipt(SqliteDatabase db, CharacterWrite write, byte[] digest, IReadOnlyList<byte[]> legacyDigests)
    {
        using var receipt = db.Prepare("SELECT revision, digest FROM operation_receipt WHERE id=?1 AND operation=?2");
        receipt.Bind(1, write.Id.ToString());
        receipt.Bind(2, write.OperationId.ToString("N"));
        if (!receipt.Step()) return null;
        var storedDigest = receipt.Blob(1);
        if (!digest.SequenceEqual(storedDigest) && !legacyDigests.Any(legacyDigest => legacyDigest.SequenceEqual(storedDigest)))
            throw new CharacterConflictException("operation id already used");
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
            timing.Cooldowns.Any(cooldown => cooldown.Group <= 0 || cooldown.Ready < 0) ||
            timing.Shields?.Any(shield => shield.Group == 0 || shield.Remaining < 0 || shield.ExpiresAtMs < 0) == true)
            throw new InvalidDataException("invalid saved timing");
        var key = id.ToString();
        foreach (var table in new[] { "character_buff", "character_cooldown", "character_shield" })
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
        foreach (var shield in timing.Shields ?? [])
        {
            using var add = db.Prepare("INSERT INTO character_shield(id, group_id, remaining, expires_at_ms) VALUES(?1, ?2, ?3, ?4)");
            add.Bind(1, key);
            add.Bind(2, shield.Group);
            add.Bind(3, shield.Remaining);
            add.Bind(4, shield.ExpiresAtMs);
            add.Step();
        }
    }

    private static void WriteState(SqliteDatabase db, CharacterWrite write, CharacterSnapshot? previous, long revision,
        int slot, V11Location location, bool updatePayload = true)
    {
        const string values = "revision=?4, scene=?5, line=?6, x=?7, y=?8, z=?9, home=?10, guild=?11, tick=?12";
        string payload = updatePayload ? ", payload=?13" : "";
        using var query = db.Prepare(previous == null ? """
            INSERT INTO character_state(id, account, slot, revision, scene, line, x, y, z, home, guild, tick, payload, format)
            VALUES(?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, 11)
            """ : $"UPDATE character_state SET {values}{payload} WHERE id=?1 AND account=?2 AND revision=?3");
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
        if (previous == null || updatePayload) query.Bind(13, write.Save);
        query.Step();
        if (db.Changes != 1) throw new CharacterConflictException("character revision changed");
    }

    private static byte[] Digest(CharacterWrite write, byte[] baseSave, CharacterQuests? quests, CharacterInventory? inventory,
        CharacterProfile? profile = null, CharacterSkills? skills = null)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        if (inventory != null) hash.AppendData([0xff]);
        if (profile != null) hash.AppendData([0xfe]);
        if (skills != null) hash.AppendData([0xfd]);
        var metadata = FormattableString.Invariant($"{write.Account}/{write.ExpectedRevision}/{write.Residence?.HomeLine}/{write.Residence?.Guild}/{write.GameTick}");
        hash.AppendData(System.Text.Encoding.ASCII.GetBytes(metadata));
        hash.AppendData([0]);
        hash.AppendData(baseSave);
        if (write.Timing is { } timing)
        {
            if (timing.Shields is { Length: > 0 } shields)
                timing = timing with { Shields = shields.OrderBy(shield => shield.Group).ToArray() };
            else if (timing.Shields != null)
                timing = timing with { Shields = null };
            hash.AppendData(System.Text.Json.JsonSerializer.SerializeToUtf8Bytes(timing));
        }
        if (quests != null) QuestSaveCodec.AppendCanonicalDigest(hash, quests);
        if (inventory != null) InventorySaveCodec.AppendCanonicalDigest(hash, inventory);
        if (profile != null) ProfileSaveCodec.AppendCanonicalDigest(hash, profile);
        if (skills != null) SkillSaveCodec.AppendCanonicalDigest(hash, skills);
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
