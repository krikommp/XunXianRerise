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
        Check.True(game.Enter(player, plane.ReadCharacter(Account, id)!.Save, 60) != null);
        return player;
    }

    private static void CheckLocation(CharacterSnapshot snapshot, Vec3F position, ushort scene = 1, byte line = 1)
    {
        var expected = new V11Location(scene, line, position.X, position.Y, position.Z);
        Check.Equal(expected, SavedLocation.Read(SaveDocument.Parse(snapshot.Save)), $"character {snapshot.Id} location");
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
            var updated = SavedPlayerState.UpdateAttributes(snapshot.Save, new Dictionary<int, int> { [35] = 777 });
            plane.UpdateCharacter(snapshot, updated);
            plane.FlushPersistence();
            Check.Equal(777, SaveDocument.Parse(store.Read(id)!.Save).Cells(10)[35]);

            snapshot = plane.ReadCharacter(Account, id)!;
            updated = SavedPlayerState.UpdateAttributes(snapshot.Save, new Dictionary<int, int> { [35] = 888 });
            plane.UpdateCharacter(snapshot, updated);
            long nextTick = Math.Max(3000, store.Read(id)!.GameTick + 1);
            plane.EnqueueCheckpoint(Account, id, 1, 1, 70, 0, 80, null, nextTick);
            plane.FlushPersistence();

            var saved = store.Read(id)!;
            Check.Equal(888, SaveDocument.Parse(saved.Save).Cells(10)[35]);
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
