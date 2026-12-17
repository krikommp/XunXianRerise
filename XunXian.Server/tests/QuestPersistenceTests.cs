using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class QuestPersistenceTests
{
    private const string AccountName = "quest-persistence";
    private const ulong CharacterId = 101;
    private static readonly ulong Account = OfflineCharacters.AccountId(AccountName);

    private static byte[] SeedSave()
    {
        using var fixture = new OfflineControlPlane();
        GatewayCharacters.Seed(fixture, AccountName, CharacterId, x: 10, z: 10);
        return fixture.ReadSave(CharacterId.ToString())!;
    }

    private static CharacterSnapshot Seed(SqliteCharacterStore store)
    {
        store.Commit(new(CharacterId, Account, 0, Guid.NewGuid(), SeedSave(), GameTick: 0));
        return store.Read(CharacterId)!;
    }

    private static OnlinePlayer Enter(OnlineGame game, OfflineControlPlane plane)
    {
        game.Combat.World.Maps = new FieldMapFixture();
        var player = new OnlinePlayer { AccountId = Account, CharacterId = CharacterId, UsesNativeWorldFeatures = false };
        Check.True(game.Enter(player, plane.ReadSave(CharacterId.ToString())!, 60) != null);
        return player;
    }

    private static byte[] WithMoney(byte[] save, int money) =>
        SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [35] = money });

    private static CharacterQuests ActiveQuest(ushort id, ulong onlyId) => new(
        new Dictionary<ushort, byte> { [id] = 2 },
        new Dictionary<ushort, SavedQuestUnit> { [id] = new(0, 0, id, onlyId, [0, 0, 0, 0]) });

    [Test]
    static void legacy_user_version_zero_migrates_quests_and_strips_payload()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-migration-");
        try
        {
            var path = Path.Combine(root.FullName, "characters.sqlite");
            var legacy = WithMoney(SeedSave(), 123);
            legacy = SavedQuests.UpdateStatus(legacy, 10, 2);
            legacy = SavedQuests.UpdateStatus(legacy, 10, 1);
            legacy = SavedQuests.UpdateStatus(legacy, 20, 2);
            legacy = SavedQuests.AppendUnit(legacy, 20, 9001, 0);
            legacy = SavedQuests.UpdateProgress(legacy, 20, 0, 3);

            using (var db = new SqliteDatabase(path))
            {
                db.Execute("""
                    PRAGMA user_version = 0;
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
                    """);
                using var insert = db.Prepare("""
                    INSERT INTO character_state (id, account, slot, revision, tick, format, payload)
                    VALUES (?1, ?2, 0, 1, 0, 11, ?3)
                    """);
                insert.Bind(1, CharacterId.ToString());
                insert.Bind(2, Account.ToString());
                insert.Bind(3, legacy);
                Check.True(!insert.Step());
            }

            using var store = new SqliteCharacterStore(path);
            var snapshot = store.Read(CharacterId)!;
            var document = SaveDocument.Parse(snapshot.Save);
            Check.True(!document.HasAnyProperty(11, 77));
            Check.Equal((int?)123, snapshot.Profile!.Money);
            var quests = snapshot.Quests!;
            Check.Equal((byte)1, quests.StatusOf(10));
            Check.Equal((byte)2, quests.StatusOf(20));
            var unit = quests.Active[20];
            Check.Equal(9001UL, unit.OnlyId);
            Check.True(unit.Progress.SequenceEqual(new ushort[] { 3, 0, 0, 0 }));

            var exported = store.ExportV11(CharacterId)!;
            Check.Equal(1, SavedQuests.ReadStatus(exported, 10));
            Check.Equal(2, SavedQuests.ReadStatus(exported, 20));
            var exportedUnit = SavedQuests.ReadUnits(exported)[20];
            Check.Equal(9001UL, exportedUnit.OnlyId);
            Check.True(exportedUnit.Progress.SequenceEqual(unit.Progress));

            using var migrated = new SqliteDatabase(path);
            using var payload = migrated.Prepare("SELECT payload FROM character_state WHERE id = ?1");
            payload.Bind(1, CharacterId.ToString());
            Check.True(payload.Step());
            Check.True(payload.Blob(0).SequenceEqual(snapshot.Save));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void quest_accept_async_kill_and_complete_commit_atomically()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-complete-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store);
            var initialAttributes = initial.Profile!.Attributes;
            using var plane = new OfflineControlPlane(database: store);
            double clock = 0;
            using var game = new OnlineGame(plane, now: () => clock);
            game.Quests.Rules = new([new(71, KillTemplate: 25124, KillCount: 2, Money: 50, Experience: 100, Skills: [4028])]);
            var player = Enter(game, plane);
            var npc = game.Combat.World.Npcs.Single(npc => npc.TemplateId == 25124);

            Check.True(game.AcceptQuest(player, 71).Any(delivery => delivery.Message is QuestStatus { QuestId: 71, Status: 2 }));
            var accepted = store.Read(CharacterId)!;
            var acceptedQuests = accepted.Quests!;
            Check.Equal((byte)2, acceptedQuests.StatusOf(71));
            Check.Equal((ushort)0, acceptedQuests.Active[71].Progress[0]);
            Check.True(!SaveDocument.Parse(accepted.Save).HasAnyProperty(11, 77));

            game.Quests.RecordKill(player, npc);
            Check.Equal((ushort)0, store.Read(CharacterId)!.Quests!.Active[71].Progress[0]);
            game.Step(clock = 2, 60);
            game.FlushPersistence();
            Check.Equal((ushort)1, store.Read(CharacterId)!.Quests!.Active[71].Progress[0]);

            game.Quests.RecordKill(player, npc);
            Check.True(game.CompleteQuest(player, 71).Any(delivery => delivery.Message is QuestStatus { QuestId: 71, Status: 1 }));
            var completed = store.Read(CharacterId)!;
            var completedQuests = completed.Quests!;
            Check.Equal((byte)1, completedQuests.StatusOf(71));
            Check.True(!completedQuests.Active.ContainsKey(71));
            var attributes = completed.Profile!.Attributes;
            Check.Equal(initialAttributes.GetValueOrDefault(PlayerAttributeIds.Money) + 50, attributes[PlayerAttributeIds.Money]);
            Check.Equal(initialAttributes.GetValueOrDefault(PlayerAttributeIds.Experience) + 100, attributes[PlayerAttributeIds.Experience]);
            Check.Equal((byte)1, completed.Skills!.Skills[4028].Rank);

            game.Step(clock = 5, 60);
            game.FlushPersistence();
            var persistedQuests = store.Read(CharacterId)!.Quests!;
            Check.Equal((byte)1, persistedQuests.StatusOf(71));
            Check.True(!persistedQuests.Active.ContainsKey(71));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void quest_commit_rollback_and_operation_receipt_replay()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-replay-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store);
            var write = new CharacterWrite(CharacterId, Account, initial.Revision, Guid.NewGuid(), WithMoney(SqliteCharacterStore.MaterializeV11(initial), 999),
                Quests: ActiveQuest(50, 5001));
            var injected = new IOException("injected");
            try
            {
                store.Commit(write, () => throw injected);
                throw new Exception("Expected the injected commit failure");
            }
            catch (IOException error) when (ReferenceEquals(error, injected)) { }

            var rolledBack = store.Read(CharacterId)!;
            Check.Equal(initial.Revision, rolledBack.Revision);
            Check.True(rolledBack.Save.SequenceEqual(initial.Save));
            Check.Equal((byte)0, rolledBack.Quests!.StatusOf(50));
            Check.True(!rolledBack.Quests!.Active.ContainsKey(50));

            Check.Equal(new CharacterReceipt(initial.Revision + 1, false), store.Commit(write));
            Check.Equal(new CharacterReceipt(initial.Revision + 1, true), store.Commit(write));
            try
            {
                store.Commit(write with { Quests = CharacterQuests.Empty });
                throw new Exception("Expected a receipt conflict when only the quests change");
            }
            catch (CharacterConflictException) { }

            var persisted = store.Read(CharacterId)!;
            Check.Equal(initial.Revision + 1, persisted.Revision);
            Check.Equal((int?)999, persisted.Profile!.Money);
            Check.True(write.Quests!.ValueEquals(persisted.Quests));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void update_character_without_quests_preserves_existing_quests()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-preserve-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store);
            var quests = ActiveQuest(15, 1501);
            store.Commit(new(CharacterId, Account, initial.Revision, Guid.NewGuid(), initial.Save, Quests: quests));
            using var plane = new OfflineControlPlane(database: store);

            var snapshot = plane.ReadCharacter(Account, CharacterId)!;
            plane.UpdateCharacter(snapshot, WithMoney(plane.Materialize(snapshot), 321));

            var persisted = store.Read(CharacterId)!;
            Check.True(quests.ValueEquals(persisted.Quests));
            Check.Equal((int?)321, persisted.Profile!.Money);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void duplicate_active_quest_only_id_is_rejected()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-duplicate-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var initial = Seed(store);
            var duplicate = new CharacterQuests(
                new Dictionary<ushort, byte> { [1] = 2, [2] = 2 },
                new Dictionary<ushort, SavedQuestUnit>
                {
                    [1] = new(0, 0, 1, 777, [0, 0, 0, 0]),
                    [2] = new(0, 0, 2, 777, [0, 0, 0, 0]),
                });
            try
            {
                store.Commit(new(CharacterId, Account, initial.Revision, Guid.NewGuid(), initial.Save, Quests: duplicate));
                throw new Exception("Expected duplicate active quest unit IDs to be rejected");
            }
            catch (Exception error) when (error is InvalidDataException or IOException) { }

            var unchanged = store.Read(CharacterId)!;
            Check.Equal(initial.Revision, unchanged.Revision);
            Check.True(CharacterQuests.Empty.ValueEquals(unchanged.Quests));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void export_v11_preserves_non_quest_properties_and_compacts_quest_deltas()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-export-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            var baseSave = WithMoney(SeedSave(), 456);
            var bloated = baseSave;
            foreach (int status in new[] { 1, 2, 1, 2, 1 })
                bloated = SavedQuests.UpdateStatus(bloated, 30, status);
            store.Commit(new(CharacterId, Account, 0, Guid.NewGuid(), bloated));

            var snapshot = store.Read(CharacterId)!;
            Check.True(!SaveDocument.Parse(snapshot.Save).HasAnyProperty(11, 77));
            var exported = store.ExportV11(CharacterId)!;
            Check.True(exported.Length < bloated.Length);
            Check.Equal(1, SavedQuests.ReadStatus(exported, 30));
            Check.Equal(456, PlayerAttributes.Read(exported)[35]);
            Check.True(SqliteCharacterStore.MatchesV11(snapshot, bloated));
            Check.True(exported.SequenceEqual(SqliteCharacterStore.MaterializeV11(snapshot)));
            Check.True(SqliteCharacterStore.MatchesV11(snapshot, bloated));
            Check.True(!SqliteCharacterStore.MatchesV11(snapshot, SavedQuests.UpdateStatus(exported, 30, 2)));
            using var plane = new OfflineControlPlane(database: store);
            Check.True(exported.SequenceEqual(plane.ExportV11(CharacterId)!));
            Check.True(exported.SequenceEqual(plane.ReadSave(CharacterId.ToString())!));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void shutdown_flushes_pending_async_kill_progress_across_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-quest-shutdown-");
        try
        {
            var path = Path.Combine(root.FullName, "characters.sqlite");
            using (var store = new SqliteCharacterStore(path))
            {
                Seed(store);
                using var plane = new OfflineControlPlane(database: store);
                using var game = new OnlineGame(plane, now: () => 0) { CheckpointIntervalSeconds = 60 };
                game.Quests.Rules = new([new(71, KillTemplate: 25124, KillCount: 5)]);
                var player = Enter(game, plane);
                var npc = game.Combat.World.Npcs.Single(npc => npc.TemplateId == 25124);

                game.AcceptQuest(player, 71);
                game.Quests.RecordKill(player, npc);
                Check.Equal((ushort)0, store.Read(CharacterId)!.Quests!.Active[71].Progress[0]);
                game.Shutdown();
                Check.Equal((ushort)1, store.Read(CharacterId)!.Quests!.Active[71].Progress[0]);
            }

            using var reopened = new SqliteCharacterStore(path);
            var quests = reopened.Read(CharacterId)!.Quests!;
            Check.Equal((byte)2, quests.StatusOf(71));
            Check.Equal((ushort)1, quests.Active[71].Progress[0]);
        }
        finally { root.Delete(true); }
    }
}
