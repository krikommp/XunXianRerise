using System.Text;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;

namespace Server;

static class ProfileAndSkillPersistenceTests
{
    private const ulong CharacterId = 701;
    private static readonly ulong AccountId = OfflineCharacters.AccountId("profile-skill");
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936)!;

    private static byte[] BaseSave(string name = "tester", int money = 100) =>
        SavedPlayerState.UpdateAttributes(
            SaveWriter.EncodePlayerSave(CharacterId, AccountId, name, sceneId: 1, gzsIndex: 1, positionXyz: [1, 0, 2]),
            new Dictionary<int, int>
            {
                [PlayerAttributeIds.Model] = 2,
                [PlayerAttributeIds.Level] = 10,
                [PlayerAttributeIds.Career] = 3,
                [PlayerAttributeIds.Health] = 500,
                [PlayerAttributeIds.Money] = money,
                [PlayerAttributeIds.Experience] = 250
            });

    [Test]
    static void user_version_two_migrates_profile_and_skills_to_four_and_strips_payload()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-migrate-");
        try
        {
            var path = Path.Combine(root.FullName, "legacy.sqlite");
            byte[] v11 = SaveWriter.EncodePlayerSave(CharacterId, AccountId, "剑仙", sceneId: 1, gzsIndex: 1, positionXyz: [1, 2, 3]);
            v11 = SavedPlayerState.UpdateAttributes(v11, new Dictionary<int, int>
            {
                [PlayerAttributeIds.Model] = 2,
                [PlayerAttributeIds.Level] = 15,
                [PlayerAttributeIds.Career] = 3,
                [PlayerAttributeIds.Money] = 999,
                [PlayerAttributeIds.Experience] = 1234,
                [PlayerAttributeIds.Health] = 500
            });
            v11 = SavedPlayerState.UpdateBitFlags(v11, new Dictionary<int, bool> { [5] = true, [100] = true });
            v11 = SavedPlayerState.SetDeathArea(v11, 42);
            var skillRaw = new byte[] { 0x01, 0x00, 0xBC, 0x0F, 0x03, 0x7A };
            var skills = new CharacterSkills(
                new Dictionary<ushort, SavedSkillRow> { [4028] = new(4028, 3, skillRaw) },
                new Dictionary<int, SavedShortcutRow> { [1] = new(1, 1, 4028) },
                new Dictionary<int, ushort> { [0] = 4028 });
            v11 = SkillSaveCodec.AppendTo(v11, skills);

            using (var raw = new SqliteDatabase(path))
            {
                raw.Execute("""
                    PRAGMA journal_mode=WAL;
                    PRAGMA foreign_keys=ON;
                    CREATE TABLE character_state (
                        id TEXT PRIMARY KEY, account TEXT NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 4),
                        revision INTEGER NOT NULL CHECK(revision > 0), scene INTEGER, line INTEGER,
                        x INTEGER, y INTEGER, z INTEGER, home INTEGER, guild TEXT, tick INTEGER NOT NULL,
                        format INTEGER NOT NULL CHECK(format = 11), payload BLOB NOT NULL,
                        UNIQUE(account, slot)
                    );
                    CREATE TABLE operation_receipt (
                        id TEXT NOT NULL REFERENCES character_state(id), operation TEXT NOT NULL,
                        revision INTEGER NOT NULL, digest BLOB NOT NULL, PRIMARY KEY(id, operation)
                    );
                    CREATE TABLE game_clock (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), tick INTEGER NOT NULL CHECK(tick >= 0)
                    );
                    CREATE TABLE character_buff (
                        id TEXT NOT NULL REFERENCES character_state(id), serial INTEGER NOT NULL, group_id INTEGER NOT NULL,
                        expires INTEGER NOT NULL, next_pulse INTEGER, interval_seconds INTEGER NOT NULL, amount INTEGER NOT NULL,
                        PRIMARY KEY(id, serial)
                    );
                    CREATE TABLE character_cooldown (
                        id TEXT NOT NULL REFERENCES character_state(id), group_id INTEGER NOT NULL, ready INTEGER NOT NULL,
                        PRIMARY KEY(id, group_id)
                    );
                    CREATE TABLE character_quest_flag (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 0 AND 12799),
                        status INTEGER NOT NULL CHECK(status BETWEEN 1 AND 3),
                        PRIMARY KEY(id, quest_id)
                    );
                    CREATE TABLE character_quest_active (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        quest_id INTEGER NOT NULL CHECK(quest_id BETWEEN 1 AND 12799),
                        only_id TEXT NOT NULL, flags INTEGER NOT NULL, timeout INTEGER NOT NULL,
                        progress_0 INTEGER NOT NULL, progress_1 INTEGER NOT NULL,
                        progress_2 INTEGER NOT NULL, progress_3 INTEGER NOT NULL,
                        PRIMARY KEY(id, quest_id), UNIQUE(id, only_id)
                    );
                    CREATE TABLE character_item (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        item_id TEXT NOT NULL, template_id INTEGER NOT NULL, position INTEGER NOT NULL,
                        quantity INTEGER NOT NULL, wear INTEGER NOT NULL, max_wear INTEGER NOT NULL,
                        flags INTEGER NOT NULL, created_at INTEGER NOT NULL, raw BLOB NOT NULL,
                        PRIMARY KEY(id, item_id), UNIQUE(id, position)
                    );
                    CREATE TABLE character_bag_capacity (
                        id TEXT NOT NULL REFERENCES character_state(id),
                        box INTEGER NOT NULL, capacity INTEGER NOT NULL,
                        PRIMARY KEY(id, box)
                    );
                    """);
                using (var insert = raw.Prepare("""
                    INSERT INTO character_state(id, account, slot, revision, scene, line, tick, format, payload)
                    VALUES(?1, ?2, 0, 1, 1, 1, 100, 11, ?3)
                    """))
                {
                    insert.Bind(1, CharacterId.ToString());
                    insert.Bind(2, AccountId.ToString());
                    insert.Bind(3, v11);
                    insert.Step();
                }
                raw.Execute("PRAGMA user_version = 2");
            }

            using (var store = new SqliteCharacterStore(path))
            {
                var snap = store.Read(CharacterId)!;
                Check.True(!SaveDocument.Parse(snap.Save).HasAnyProperty(7, 10, 15, 30, 75, 22, 23, 86));
                var profile = snap.Profile!;
                Check.Equal("剑仙", profile.NameUtf8);
                Check.True(Gbk.GetBytes("剑仙").SequenceEqual(profile.NameGbk!));
                Check.Equal((int?)15, profile.Level);
                Check.Equal((int?)999, profile.Money);
                Check.Equal(500, profile.Attributes[PlayerAttributeIds.Health]);
                Check.True(profile.Flags.Contains(5) && profile.Flags.Contains(100));
                Check.Equal((ushort?)42, profile.DeadArea);

                var readSkills = snap.Skills!;
                Check.Equal((byte)3, readSkills.Skills[4028].Rank);
                Check.Equal((byte)0x7A, readSkills.Skills[4028].Raw[5]);
                Check.Equal(new SavedShortcutRow(1, 1, 4028), readSkills.Shortcuts[1]);
                Check.Equal((ushort)4028, readSkills.SummonAuto[0]);

                var exported = store.ExportV11(CharacterId)!;
                Check.True(SqliteCharacterStore.MatchesV11(snap, exported));
                Check.Equal(999, PlayerAttributes.Read(exported)[PlayerAttributeIds.Money]);
                Check.Equal(3, SavedSkills.ReadPlayerSkills(exported)[4028]);
            }

            using (var check = new SqliteDatabase(path))
            {
                using (var uv = check.Prepare("PRAGMA user_version"))
                {
                    Check.True(uv.Step());
                    Check.Equal(5L, uv.Integer(0));
                }
                using (var core = check.Prepare("SELECT name_utf8, money FROM character_state WHERE id=?1"))
                {
                    core.Bind(1, CharacterId.ToString());
                    Check.True(core.Step());
                    Check.Equal("剑仙", core.Text(0));
                    Check.Equal(999L, core.Integer(1));
                }
                using (var sparse = check.Prepare("SELECT attr_id FROM character_attribute WHERE id=?1"))
                {
                    sparse.Bind(1, CharacterId.ToString());
                    List<long> ids = [];
                    while (sparse.Step()) ids.Add(sparse.Integer(0));
                    Check.True(!ids.Contains(PlayerAttributeIds.Money));
                    Check.True(ids.Contains(PlayerAttributeIds.Health));
                }
            }
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void core_column_wins_over_stale_attribute_row_on_read_and_export()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-core-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            using (var store = new SqliteCharacterStore(path))
                store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), BaseSave(money: 100), GameTick: 10));

            using (var raw = new SqliteDatabase(path))
                raw.Execute($"UPDATE character_state SET money = 2500 WHERE id = '{CharacterId}'");

            using (var store = new SqliteCharacterStore(path))
            {
                Check.Equal((int?)2500, store.Read(CharacterId)!.Profile!.Money);
                Check.Equal(2500, PlayerAttributes.Read(store.ExportV11(CharacterId)!)[PlayerAttributeIds.Money]);
            }
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void skill_opaque_bytes_preserved_and_rank_column_overrides_raw_on_export()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-skill-raw-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            var rawBytes = new byte[] { 0x01, 0x09, 0xBC, 0x0F, 0x01, 0xE7 };
            var skills = new CharacterSkills(
                new Dictionary<ushort, SavedSkillRow> { [4028] = new(4028, 1, rawBytes) },
                new Dictionary<int, SavedShortcutRow>(),
                new Dictionary<int, ushort>());
            using (var store = new SqliteCharacterStore(path))
                store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), BaseSave(), GameTick: 10, Skills: skills));

            using (var raw = new SqliteDatabase(path))
                raw.Execute($"UPDATE character_skill SET rank = 5 WHERE id = '{CharacterId}' AND skill_id = 4028");

            using (var store = new SqliteCharacterStore(path))
            {
                var exported = store.ExportV11(CharacterId)!;
                var row = SkillSaveCodec.Read(exported).Skills[4028];
                Check.Equal((byte)5, row.Rank);
                Check.Equal((byte)5, row.Raw[4]);
                Check.Equal((byte)0x09, row.Raw[1]);
                Check.Equal((byte)0xE7, row.Raw[5]);
            }
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void profile_and_skill_commit_rollback_and_receipt_replay_conflict()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-rollback-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            using var store = new SqliteCharacterStore(path);
            store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), BaseSave(money: 100), GameTick: 10));
            var snap = store.Read(CharacterId)!;
            var newAttrs = new Dictionary<int, int>(snap.Profile!.Attributes) { [PlayerAttributeIds.Money] = 500 };
            var newProfile = snap.Profile with { Attributes = newAttrs };
            var newSkills = new CharacterSkills(
                new Dictionary<ushort, SavedSkillRow> { [4028] = new(4028, 2, [1, 0, 0xBC, 0x0F, 2, 0]) },
                new Dictionary<int, SavedShortcutRow>(),
                new Dictionary<int, ushort>());
            var write = new CharacterWrite(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save,
                GameTick: 20, Profile: newProfile, Skills: newSkills);

            bool threw = false;
            try { store.Commit(write, () => throw new IOException("boom")); }
            catch (IOException) { threw = true; }
            Check.True(threw);
            Check.Equal((int?)100, store.Read(CharacterId)!.Profile!.Money);
            Check.True(!store.Read(CharacterId)!.Skills!.Skills.ContainsKey(4028));

            Check.Equal(new CharacterReceipt(2, false), store.Commit(write));
            Check.Equal(new CharacterReceipt(2, true), store.Commit(write));

            bool conflict = false;
            try { store.Commit(write with { Skills = CharacterSkills.Empty }); }
            catch (CharacterConflictException) { conflict = true; }
            Check.True(conflict);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void partial_update_without_profile_or_skills_preserves_existing_rows()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-partial-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            using var store = new SqliteCharacterStore(path);
            byte[] save = SavedPlayerState.SetDeathArea(BaseSave("测试", 300), 7);
            save = SavedSkills.GrantPlayerSkills(save, [4028]).Blob;
            store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), save, GameTick: 10));

            var snap = store.Read(CharacterId)!;
            store.Commit(new(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save,
                GameTick: 20, Quests: CharacterQuests.Empty));

            var after = store.Read(CharacterId)!;
            Check.Equal("测试", after.Profile!.NameUtf8);
            Check.Equal((int?)300, after.Profile.Money);
            Check.Equal((ushort?)7, after.Profile.DeadArea);
            Check.True(after.Skills!.Skills.ContainsKey(4028));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void bit_flags_round_trip_and_removal()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-flags-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            using var store = new SqliteCharacterStore(path);
            store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), BaseSave(), GameTick: 10));
            var snap = store.Read(CharacterId)!;
            var set1 = new HashSet<int> { 0, 7, 8, 511, 1023 };
            store.Commit(new(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save,
                GameTick: 20, Profile: snap.Profile! with { Flags = set1 }));
            Check.True(set1.SetEquals(SavedPlayerState.UnlockedFlags(SaveDocument.Parse(store.ExportV11(CharacterId)!))));

            snap = store.Read(CharacterId)!;
            var set2 = new HashSet<int> { 0, 7, 16, 511 };
            store.Commit(new(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save,
                GameTick: 30, Profile: snap.Profile! with { Flags = set2 }));
            Check.True(set2.SetEquals(SavedPlayerState.UnlockedFlags(SaveDocument.Parse(store.ExportV11(CharacterId)!))));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void shortcuts_and_summon_auto_round_trip_and_update()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-shortcuts-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            using var store = new SqliteCharacterStore(path);
            store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), BaseSave(), GameTick: 10));
            var snap = store.Read(CharacterId)!;
            var s1 = new CharacterSkills(
                new Dictionary<ushort, SavedSkillRow>(),
                new Dictionary<int, SavedShortcutRow> { [1] = new(1, 1, 4028), [2] = new(2, 2, 100) },
                new Dictionary<int, ushort> { [0] = 4028, [1] = 4029 });
            store.Commit(new(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save, GameTick: 20, Skills: s1));

            var exported = store.ExportV11(CharacterId)!;
            var props = SavedSkills.ReadPlayerShortcutProperties(exported);
            Check.Equal(1, props[22][1]);
            Check.Equal(4028, props[23][1]);
            Check.Equal(2, props[22][2]);
            Check.Equal(100, props[23][2]);
            Check.True(new[] { 4028, 4029 }.SequenceEqual(SavedSkills.ReadSoldierAuto(exported, 20)));

            snap = store.Read(CharacterId)!;
            var s2 = s1 with { Shortcuts = new Dictionary<int, SavedShortcutRow> { [1] = new(1, 1, 4029) } };
            store.Commit(new(CharacterId, AccountId, snap.Revision, Guid.NewGuid(), snap.Save, GameTick: 30, Skills: s2));
            var after = store.Read(CharacterId)!.Skills!;
            Check.Equal(1, after.Shortcuts.Count);
            Check.Equal(4029, after.Shortcuts[1].Action);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void export_v11_compacts_bloated_attribute_and_flag_deltas()
    {
        var root = Directory.CreateTempSubdirectory("xx-ps-compact-");
        try
        {
            var path = Path.Combine(root.FullName, "test.sqlite");
            byte[] bloated = BaseSave(money: 1);
            for (int i = 0; i < 30; i++)
            {
                bloated = SavedPlayerState.UpdateAttributes(bloated, new Dictionary<int, int> { [PlayerAttributeIds.Money] = 100 + i });
                bloated = SavedPlayerState.UpdateBitFlags(bloated, new Dictionary<int, bool> { [12] = (i & 1) == 0 });
            }
            using var store = new SqliteCharacterStore(path);
            store.Commit(new(CharacterId, AccountId, 0, Guid.NewGuid(), bloated, GameTick: 10));
            Check.True(!SaveDocument.Parse(store.Read(CharacterId)!.Save).HasAnyProperty(7, 10, 15, 30));
            var exported = store.ExportV11(CharacterId)!;
            Check.True(exported.Length < bloated.Length);
            Check.Equal(129, PlayerAttributes.Read(exported)[PlayerAttributeIds.Money]);
            Check.True(!SavedPlayerState.UnlockedFlags(SaveDocument.Parse(exported)).Contains(12));
        }
        finally { root.Delete(true); }
    }
}
