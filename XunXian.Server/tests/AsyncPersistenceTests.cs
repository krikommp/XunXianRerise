using XunXian.Core;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class AsyncPersistenceTests
{
    private const string AccountName = "checkpoint";
    private static readonly ulong Account = OfflineCharacters.AccountId(AccountName);

    private static void Seed(SqliteCharacterStore store, ulong id, float x = 0, float z = 0)
    {
        using var fixture = new OfflineControlPlane();
        GatewayCharacters.Seed(fixture, AccountName, id, x, z);
        store.Commit(new(id, Account, 0, Guid.NewGuid(), fixture.ReadCharacter(Account, id)!.Save, GameTick: 0));
    }

    private static OnlinePlayer Enter(OnlineGame game, OfflineControlPlane plane, ulong id)
    {
        var player = new OnlinePlayer { AccountId = Account, CharacterId = id };
        Check.True(game.Enter(player, plane.ReadSave(id.ToString())!, 60) != null);
        return player;
    }

    private static void CheckLocation(CharacterSnapshot snapshot, Vec3F position, ushort scene = 1, byte line = 1)
    {
        var expected = new V11Location(scene, line, position.X, position.Y, position.Z);
        Check.Equal(expected, SavedLocation.Read(SaveDocument.Parse(snapshot.Save)), $"character {snapshot.Id} location");
    }

    private static void CheckVitals(byte[] v11, CombatVitalsCheckpoint expected)
    {
        var attributes = PlayerAttributes.Read(v11);
        Check.Equal(expected, new CombatVitalsCheckpoint(attributes[7], attributes[8], attributes[9], attributes[10]));
    }

    [Test]
    static void vitals_only_checkpoint_persists_across_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-vitals-");
        try
        {
            const ulong id = 101;
            var path = Path.Combine(root.FullName, "characters.sqlite");
            var vitals = new CombatVitalsCheckpoint(111, 22, 33, 44);
            CharacterSnapshot before;
            using (var store = new SqliteCharacterStore(path))
            {
                Seed(store, id);
                before = store.Read(id)!;
                using var plane = new OfflineControlPlane(database: store);
                plane.EnqueueCheckpoint(Account, id, 1, 1, 0, 0, 0, null, 2000, vitals: vitals);
                plane.FlushPersistence();
            }

            using var reopened = new SqliteCharacterStore(path);
            var saved = reopened.Read(id)!;
            Check.Equal(before.Revision + 1, saved.Revision);
            Check.True(before.Save.SequenceEqual(saved.Save));
            Check.Equal(before.Profile!.Money, saved.Profile!.Money);
            CheckVitals(reopened.ExportV11(id)!, vitals);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void unchanged_vitals_checkpoint_does_not_bump_revision()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-unchanged-vitals-");
        try
        {
            const ulong id = 101;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, id);
            var checkpoint = new CharacterCheckpoint(id, Account, 1, 1, 0, 0, 0, null, 2000)
                { Vitals = new(111, 22, 33, 44) };
            Check.Equal(id, store.CommitCheckpoints([checkpoint], null).Committed.Single());
            long revision = store.Read(id)!.Revision;

            var replay = store.CommitCheckpoints([checkpoint with { GameTick = 3000 }], null);
            Check.Equal(0, replay.Committed.Count);
            Check.Equal(0, replay.Failed.Count);
            Check.Equal(revision, store.Read(id)!.Revision);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void movement_checkpoint_merges_into_pending_combat_state()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-merge-");
        try
        {
            const ulong id = 101, blockerId = 102;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, id);
            Seed(store, blockerId);
            var vitals = new CombatVitalsCheckpoint(111, 22, 33, 44);
            var timing = new CharacterTiming([new SavedBuff(1, 99, 5000)], []);
            var combat = new CharacterCheckpoint(id, Account, 1, 1, 0, 0, 0, timing, 2000) { Vitals = vitals };
            var blocker = new CharacterCheckpoint(blockerId, Account, 1, 1, 10, 0, 10, null, 1000);
            using var queue = new CharacterWriteQueue(store, maxBatchSize: 1);

            var result = store.CommitCheckpoints([blocker], null, _ =>
            {
                queue.Enqueue(blocker);
                queue.Enqueue(combat);
                queue.Enqueue(new(id, Account, 1, 1, 20, 0, 30, null, 3000));
            });
            Check.Equal(blockerId, result.Committed.Single());
            queue.WaitForIdle(id);
            queue.Flush();

            var saved = store.Read(id)!;
            Check.Equal(2L, saved.Revision);
            CheckLocation(saved, new(20, 0, 30));
            Check.Equal(timing.Buffs.Single(), saved.Timing!.Buffs.Single());
            CheckVitals(store.ExportV11(id)!, vitals);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void failed_combat_checkpoint_rolls_back_and_retains_state_for_movement_retry()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-vitals-retry-");
        try
        {
            const ulong id = 101;
            var path = Path.Combine(root.FullName, "characters.sqlite");
            using var store = new SqliteCharacterStore(path);
            Seed(store, id);
            var before = store.Read(id)!;
            byte[] beforeV11 = store.ExportV11(id)!;
            using var raw = new SqliteDatabase(path);
            raw.Execute("""
                CREATE TRIGGER reject_shield BEFORE INSERT ON character_shield
                BEGIN SELECT RAISE(ABORT, 'checkpoint can be retried'); END;
                """);

            var vitals = new CombatVitalsCheckpoint(111, 22, 33, 44);
            var shield = new SavedShield(99, 30, 5000);
            var timing = new CharacterTiming([new SavedBuff(1, 99, 5000)], [], [shield]);
            using var queue = new CharacterWriteQueue(store);
            queue.Enqueue(new(id, Account, 1, 1, 0, 0, 0, timing, 2000) { Vitals = vitals });
            queue.Flush();
            Check.Equal(id, queue.DrainFailed().Single());
            var unchanged = store.Read(id)!;
            Check.Equal(before.Revision, unchanged.Revision);
            Check.Equal(0, unchanged.Timing!.Buffs.Length);
            Check.True(unchanged.Timing.Shields == null);
            Check.True(beforeV11.SequenceEqual(store.ExportV11(id)!));

            raw.Execute("DROP TRIGGER reject_shield");
            queue.Enqueue(new(id, Account, 1, 1, 20, 0, 30, null, 3000));
            queue.Flush();
            Check.Equal(0, queue.DrainFailed().Length);
            var saved = store.Read(id)!;
            Check.Equal(before.Revision + 1, saved.Revision);
            CheckLocation(saved, new(20, 0, 30));
            Check.Equal(timing.Buffs.Single(), saved.Timing!.Buffs.Single());
            Check.Equal(shield, saved.Timing.Shields!.Single());
            CheckVitals(store.ExportV11(id)!, vitals);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void schema_four_migrates_shield_timing_and_recovers_it_after_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-shield-");
        try
        {
            const ulong id = 101;
            var path = Path.Combine(root.FullName, "characters.sqlite");
            using (var store = new SqliteCharacterStore(path))
                Seed(store, id);
            using (var raw = new SqliteDatabase(path))
                raw.Execute("DROP TABLE character_shield; PRAGMA user_version = 4;");

            var shield = new SavedShield(99, 30, 5000);
            var timing = new CharacterTiming([], [], [shield]);
            var checkpoint = new CharacterCheckpoint(id, Account, 1, 1, 0, 0, 0, timing, 2000);
            using (var migrated = new SqliteCharacterStore(path))
            {
                Check.True(migrated.Read(id)!.Timing!.Shields == null);
                Check.Equal(id, migrated.CommitCheckpoints([checkpoint], null).Committed.Single());
            }

            using var reopened = new SqliteCharacterStore(path);
            Check.Equal(shield, reopened.Read(id)!.Timing!.Shields!.Single());
            Check.Equal(0, reopened.CommitCheckpoints([checkpoint], null).Committed.Count);
            var clear = checkpoint with { Timing = new([], [], []), GameTick = 3000 };
            Check.Equal(id, reopened.CommitCheckpoints([clear], null).Committed.Single());
            Check.True(reopened.Read(id)!.Timing!.Shields == null);

            var saved = reopened.Read(id)!;
            var write = new CharacterWrite(id, Account, saved.Revision, Guid.NewGuid(), reopened.ExportV11(id)!,
                GameTick: 4000, Timing: timing);
            var receipt = reopened.Commit(write);
            Check.True(!receipt.Replayed);
            Check.Equal(new CharacterReceipt(receipt.Revision, true), reopened.Commit(write));
            Check.Equal(shield, reopened.Read(id)!.Timing!.Shields!.Single());
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void async_checkpoint_skips_idle_players_without_bumping_revision()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-idle-");
        try
        {
            const ulong id = 101;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, id);
            using var plane = new OfflineControlPlane(database: store);
            double clock = 0;
            using var game = new OnlineGame(plane, now: () => clock);
            var player = Enter(game, plane, id);
            long initialRevision = store.Read(id)!.Revision;

            game.Step(clock = 2, 60);
            game.Step(clock = 5, 60);
            game.Step(clock = 10, 60);
            game.FlushPersistence();
            Check.Equal(initialRevision, store.Read(id)!.Revision);

            var position = new Vec3F(15, 0, 20);
            player.MoveTo(position, 1);
            clock = 12;
            game.Step(clock, 60);
            game.FlushPersistence();

            var saved = store.Read(id)!;
            Check.Equal(initialRevision + 1, saved.Revision);
            CheckLocation(saved, position);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void batch_commit_checkpoints_writes_multiple_players_and_clock_in_one_call()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-batch-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            CharacterCheckpoint[] checkpoints =
            [
                new(101, Account, 2, 2, 10, 1, 20, null, 4000),
                new(102, Account, 3, 3, 30, 2, 40, null, 4100),
                new(103, Account, 4, 4, 50, 3, 60, null, 4200)
            ];
            var revisions = new Dictionary<ulong, long>();
            foreach (var checkpoint in checkpoints)
            {
                Seed(store, checkpoint.Id);
                revisions.Add(checkpoint.Id, store.Read(checkpoint.Id)!.Revision);
            }

            var result = store.CommitCheckpoints(checkpoints, 5000);

            Check.Equal(3, result.Committed.Count);
            Check.Equal(0, result.Failed.Count);
            foreach (var checkpoint in checkpoints)
            {
                Check.True(result.Committed.Contains(checkpoint.Id));
                var saved = store.Read(checkpoint.Id)!;
                Check.Equal(revisions[checkpoint.Id] + 1, saved.Revision);
                CheckLocation(saved, new(checkpoint.X, checkpoint.Y, checkpoint.Z), (ushort)checkpoint.Scene, (byte)checkpoint.Line);
            }
            Check.True(store.GameTick() >= 5000);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void batch_commit_checkpoints_isolates_single_character_failure_with_savepoint()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-savepoint-");
        try
        {
            const ulong firstId = 101, secondId = 102;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, firstId, x: 1, z: 2);
            Seed(store, secondId, x: 3, z: 4);
            long firstRevision = store.Read(firstId)!.Revision;
            long secondRevision = store.Read(secondId)!.Revision;
            var first = new CharacterCheckpoint(firstId, Account, 2, 2, 11, 0, 22, null, 6000);
            var second = new CharacterCheckpoint(secondId, Account, 3, 3, 33, 0, 44, null, 6000);

            var result = store.CommitCheckpoints([first, second], 6000, id =>
            {
                if (id == firstId) throw new IOException("boom");
            });

            Check.Equal(secondId, result.Committed.Single());
            var failure = result.Failed.Single();
            Check.Equal(firstId, failure.Id);
            Check.True(failure.Reason.Contains("boom", StringComparison.Ordinal));
            var unchanged = store.Read(firstId)!;
            Check.Equal(firstRevision, unchanged.Revision);
            CheckLocation(unchanged, new(1, 0, 2));
            var committed = store.Read(secondId)!;
            Check.Equal(secondRevision + 1, committed.Revision);
            CheckLocation(committed, new(33, 0, 44), scene: 3, line: 3);
            Check.True(store.GameTick() >= 6000);

            var retry = store.CommitCheckpoints([first], null);
            Check.Equal(firstId, retry.Committed.Single());
            Check.Equal(0, retry.Failed.Count);
            var retried = store.Read(firstId)!;
            Check.Equal(firstRevision + 1, retried.Revision);
            CheckLocation(retried, new(11, 0, 22), scene: 2, line: 2);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void queued_checkpoint_does_not_overwrite_immediate_business_write()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-business-");
        try
        {
            const ulong id = 101;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, id);
            store.Checkpoint(2000);
            using var plane = new OfflineControlPlane(database: store);

            plane.EnqueueCheckpoint(Account, id, 1, 1, 50, 0, 60, null, 2000);
            var snapshot = plane.ReadCharacter(Account, id)!;
            var updated = SavedPlayerState.UpdateAttributes(plane.Materialize(snapshot), new Dictionary<int, int> { [35] = 777 });
            plane.UpdateCharacter(snapshot, updated);
            plane.FlushPersistence();
            Check.Equal((int?)777, store.Read(id)!.Profile!.Money);

            snapshot = plane.ReadCharacter(Account, id)!;
            updated = SavedPlayerState.UpdateAttributes(plane.Materialize(snapshot), new Dictionary<int, int> { [35] = 888 });
            plane.UpdateCharacter(snapshot, updated);
            long nextTick = Math.Max(3000, store.Read(id)!.GameTick + 1);
            plane.EnqueueCheckpoint(Account, id, 1, 1, 70, 0, 80, null, nextTick);
            plane.FlushPersistence();

            var saved = store.Read(id)!;
            Check.Equal((int?)888, saved.Profile!.Money);
            CheckLocation(saved, new(70, 0, 80));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void invalidate_checkpoint_prevents_stale_location_after_transfer()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-transfer-");
        try
        {
            const ulong id = 101;
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "characters.sqlite"));
            Seed(store, id);
            store.Checkpoint(1000);
            using var plane = new OfflineControlPlane(database: store);

            plane.EnqueueCheckpoint(Account, id, 1, 1, 10, 0, 10, null, 1000);
            plane.InvalidateCheckpoint(id);
            var snapshot = plane.ReadCharacter(Account, id)!;
            plane.UpdateCharacter(snapshot, SavedLocation.RelocatePlayerSave(snapshot.Save, 2, 1, [99, 0, 99]));
            plane.FlushPersistence();

            CheckLocation(store.Read(id)!, new(99, 0, 99), scene: 2);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void shutdown_flushes_online_player_position_and_clock_for_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-shutdown-");
        try
        {
            const ulong id = 101;
            var path = Path.Combine(root.FullName, "characters.sqlite");
            var position = new Vec3F(33, 0, 44);
            using (var store = new SqliteCharacterStore(path))
            using (var plane = new OfflineControlPlane(database: store))
            {
                Seed(store, id);
                double clock = 1.0;
                using var game = new OnlineGame(plane, now: () => clock) { CheckpointIntervalSeconds = 60 };
                var player = Enter(game, plane, id);
                player.MoveTo(position, 1);
                clock = 2.5;
                game.Shutdown();

                CheckLocation(store.Read(id)!, position);
                Check.True(store.GameTick() >= 2500);
            }

            using var reopened = new SqliteCharacterStore(path);
            CheckLocation(reopened.Read(id)!, position);
            Check.True(reopened.GameTick() >= 2500);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void dispose_releases_windows_sqlite_file_handles_immediately()
    {
        var root = Directory.CreateTempSubdirectory("xx-async-dispose-");
        try
        {
            const ulong id = 101;
            var path = Path.Combine(root.FullName, "characters.sqlite");
            using (var store = new SqliteCharacterStore(path))
            using (var plane = new OfflineControlPlane(database: store))
            {
                Seed(store, id);
                plane.EnqueueCheckpoint(Account, id, 1, 1, 15, 0, 25, null, 2000);
            }

            Directory.Delete(root.FullName, true);
            Check.True(!Directory.Exists(root.FullName));
        }
        finally { if (Directory.Exists(root.FullName)) root.Delete(true); }
    }
}
