using XunXian.Core;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class OnlineMemoryAuthorityTests
{
    private const string AccountName = "memory-authority";
    private const ulong CharacterId = 101;
    private static readonly ulong Account = OfflineCharacters.AccountId(AccountName);
    private static readonly CombatVitalsCheckpoint InitialVitals = new(31, 24, 17, 12);
    private static readonly CombatVitalsCheckpoint ChangedVitals = new(25, 18, 11, 9);
    private static readonly SavedShield Shield = new(99, 30, 50000);

    [Test]
    static void player_generation_changes_when_the_same_actor_id_is_reused()
    {
        using var plane = new OfflineControlPlane();
        GatewayCharacters.Seed(plane, AccountName, CharacterId, 0, 0);
        using var game = new OnlineGame(plane, now: () => 0);
        var player = Enter(game, plane);
        var actor = new PlayerCombatActor(player);
        var previous = actor.Ref;
        Check.True(previous.Generation > 0);

        Check.True(game.Transfer(player, 2, new Vec3F(1, 0, 2), 60).Count > 0);
        Check.Equal(previous.ObjectId, actor.Ref.ObjectId);
        Check.True(actor.Ref.Generation > previous.Generation);
        Check.True(actor.Ref != previous);
        long transferred = actor.Ref.Generation;

        game.Leave(player);
        Check.True(!actor.IsAlive);
        var rejoined = Enter(game, plane);
        Check.True(rejoined.Generation > transferred);
    }

    [Test]
    static void entry_loads_saved_vitals_and_unexpired_shields()
    {
        WithDatabase(path =>
        {
            using var store = new SqliteCharacterStore(path);
            using var plane = new OfflineControlPlane(database: store);
            using var game = new OnlineGame(plane, now: () => 1);
            var player = Enter(game, plane);
            var actor = new PlayerCombatActor(player);
            Check.Equal(InitialVitals, player.CaptureVitals());
            Check.Equal(InitialVitals.Rage, actor.Rage);
            Check.Equal(InitialVitals.Stamina, actor.Stamina);
            Check.Equal((Shield.Remaining, Shield.ExpiresAtMs), player.CombatShields[Shield.Group]);
            Check.Equal(1, player.CombatShields.Count);
        }, [Shield, new(100, 1, 500)]);
    }

    [Test]
    static void stationary_vitals_and_timing_checkpoints_survive_reopen()
    {
        WithDatabase(path =>
        {
            using (var store = new SqliteCharacterStore(path))
            using (var plane = new OfflineControlPlane(database: store))
            {
                double clock = 0;
                using var game = new OnlineGame(plane, now: () => clock);
                var player = Enter(game, plane);
                SetVitals(player, ChangedVitals);
                game.Step(clock = 2, 60);
                game.FlushPersistence();
                Check.Equal(ChangedVitals, ReadVitals(store.ExportV11(CharacterId)!));

                player.CombatShields[Shield.Group] = (Shield.Remaining, Shield.ExpiresAtMs);
                player.MarkTimingDirty();
                game.Step(clock = 4, 60);
                game.FlushPersistence();
            }

            using var reopened = new SqliteCharacterStore(path);
            using var reopenedPlane = new OfflineControlPlane(database: reopened);
            using var reopenedGame = new OnlineGame(reopenedPlane, now: () => 4);
            var restored = Enter(reopenedGame, reopenedPlane);
            Check.Equal(ChangedVitals, restored.CaptureVitals());
            Check.Equal((Shield.Remaining, Shield.ExpiresAtMs), restored.CombatShields[Shield.Group]);
        });
    }

    [Test]
    static void failed_checkpoint_rolls_back_and_retries_without_another_dirty_mark()
    {
        WithDatabase(path =>
        {
            using var store = new SqliteCharacterStore(path);
            using var plane = new OfflineControlPlane(database: store);
            using var raw = new SqliteDatabase(path);
            using var game = new OnlineGame(plane, now: () => 0) { CheckpointIntervalSeconds = 60 };
            var player = Enter(game, plane);
            long revision = store.Read(CharacterId)!.Revision;
            raw.Execute("""
                CREATE TRIGGER reject_memory_shield BEFORE INSERT ON character_shield
                BEGIN SELECT RAISE(ABORT, 'checkpoint failure'); END;
                """);

            SetVitals(player, ChangedVitals);
            player.CombatShields[Shield.Group] = (Shield.Remaining, Shield.ExpiresAtMs + 120000);
            player.MarkTimingDirty();
            game.Step(2, 60);
            game.FlushPersistence();
            Check.Equal(revision, store.Read(CharacterId)!.Revision);
            Check.Equal(InitialVitals, ReadVitals(store.ExportV11(CharacterId)!));
            Check.Equal(ChangedVitals, player.CaptureVitals());

            raw.Execute("DROP TRIGGER reject_memory_shield");
            game.Step(3, 60);
            game.FlushPersistence();
            var saved = store.Read(CharacterId)!;
            Check.Equal(revision + 1, saved.Revision);
            Check.Equal(ChangedVitals, ReadVitals(store.ExportV11(CharacterId)!));
            Check.Equal(Shield with { ExpiresAtMs = Shield.ExpiresAtMs + 120000 }, saved.Timing!.Shields!.Single());
        });
    }

    [Test]
    static void save_session_writes_unscheduled_vitals_and_shields_without_bumping_idle_revision()
    {
        WithDatabase(path =>
        {
            using var store = new SqliteCharacterStore(path);
            using var plane = new OfflineControlPlane(database: store);
            using var game = new OnlineGame(plane, now: () => 0);
            var player = Enter(game, plane);
            SetVitals(player, ChangedVitals);
            player.CombatShields[Shield.Group] = (Shield.Remaining, Shield.ExpiresAtMs);
            player.MarkTimingDirty();

            game.SaveSession(player);
            var saved = store.Read(CharacterId)!;
            Check.Equal(ChangedVitals, ReadVitals(store.ExportV11(CharacterId)!));
            Check.Equal(Shield, saved.Timing!.Shields!.Single());
            game.SaveSession(player);
            Check.Equal(saved.Revision, store.Read(CharacterId)!.Revision);
        });
    }

    private static void WithDatabase(Action<string> run, SavedShield[]? shields = null)
    {
        var root = Directory.CreateTempSubdirectory("xx-memory-authority-");
        try
        {
            var path = Path.Combine(root.FullName, "characters.sqlite");
            using (var fixture = new OfflineControlPlane())
            using (var store = new SqliteCharacterStore(path))
            {
                GatewayCharacters.Seed(fixture, AccountName, CharacterId, 0, 0);
                var seed = fixture.ReadCharacter(Account, CharacterId)!.Save;
                seed = SavedPlayerState.UpdateAttributes(seed, new Dictionary<int, int>
                {
                    [PlayerAttributeIds.Health] = InitialVitals.Health,
                    [PlayerAttributeIds.Mana] = InitialVitals.Mana,
                    [PlayerAttributeIds.Rage] = InitialVitals.Rage,
                    [PlayerAttributeIds.CurrentStamina] = InitialVitals.Stamina
                });
                store.Commit(new(CharacterId, Account, 0, Guid.NewGuid(), seed, GameTick: 0,
                    Timing: new([], [], shields)));
            }
            run(path);
        }
        finally { root.Delete(true); }
    }

    private static OnlinePlayer Enter(OnlineGame game, OfflineControlPlane plane)
    {
        var player = new OnlinePlayer { AccountId = Account, CharacterId = CharacterId };
        Check.True(game.Enter(player, plane.ReadSave(CharacterId.ToString())!, 60) != null);
        return player;
    }

    private static void SetVitals(OnlinePlayer player, CombatVitalsCheckpoint vitals)
    {
        player.CombatHealth = vitals.Health;
        player.CombatMana = vitals.Mana;
        player.CombatRage = vitals.Rage;
        player.CombatStamina = vitals.Stamina;
        player.MarkVitalsDirty();
    }

    private static CombatVitalsCheckpoint ReadVitals(byte[] save)
    {
        var attributes = PlayerAttributes.Read(save);
        return new(attributes[PlayerAttributeIds.Health], attributes[PlayerAttributeIds.Mana],
            attributes[PlayerAttributeIds.Rage], attributes[PlayerAttributeIds.CurrentStamina]);
    }
}
