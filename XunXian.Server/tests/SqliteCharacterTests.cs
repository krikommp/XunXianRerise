using XunXian.Core;
using System.Diagnostics;
using XunXian.CharacterStore;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class SqliteCharacterTests
{
    static (int ExitCode, string Output, string Error) RunCharacterStore(params string[] args)
    {
        var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
        {
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            ArgumentList = { typeof(CharacterStoreCommands).Assembly.Location }
        };
        foreach (var arg in args) start.ArgumentList.Add(arg);
        using var process = Process.Start(start) ?? throw new InvalidOperationException("Could not start character store CLI");
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        if (!process.WaitForExit(10000))
        {
            process.Kill();
            process.WaitForExit();
            throw new TimeoutException("Character store CLI did not exit");
        }
        return (process.ExitCode, output.GetAwaiter().GetResult(), error.GetAwaiter().GetResult());
    }

    [Test]
    static void sqlite_character_directory_returns_only_owned_characters_in_slot_order()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-directory-");
        try
        {
            using var store = new SqliteCharacterStore(Path.Combine(root.FullName, "test.sqlite"));
            using var plane = new OfflineControlPlane(database: store);
            GatewayCharacters.Seed(plane, "roster", 93);
            GatewayCharacters.Seed(plane, "other", 94);
            GatewayCharacters.Seed(plane, "roster", 91);
            GatewayCharacters.Seed(plane, "roster", 92);

            var directory = new CharacterDirectory(plane);
            Check.True(directory.Owned(OfflineCharacters.AccountId("roster")).SequenceEqual([93UL, 91UL, 92UL]));
            Check.True(directory.Owned(OfflineCharacters.AccountId("other")).SequenceEqual([94UL]));
            Check.Equal(0, directory.Owned(OfflineCharacters.AccountId("missing")).Length);
            Check.Equal(0, directory.Owned(0).Length);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static async Task periodic_backup_publishes_a_restorable_copy()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-schedule-");
        try
        {
            string db = Path.Combine(root.FullName, "source.sqlite");
            string destination = Path.Combine(root.FullName, "backups");
            using var store = new SqliteCharacterStore(db);
            store.Checkpoint(400);
            using var stop = new CancellationTokenSource();
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(3));
            var scheduled = CharacterStoreBackup.BackupPeriodically(db, destination, TimeSpan.FromMilliseconds(30), stop.Token);
            try
            {
                while (!Directory.EnumerateFiles(destination, "*.sqlite").Any()) await Task.Delay(10, timeout.Token);
            }
            finally
            {
                stop.Cancel();
                try { await scheduled; }
                catch (OperationCanceledException) when (stop.IsCancellationRequested) { }
            }
            using var restored = new SqliteCharacterStore(Directory.EnumerateFiles(destination, "*.sqlite").First());
            Check.Equal(400L, restored.GameTick());
            Check.True(!Directory.EnumerateFiles(destination, "*.tmp").Any());
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void sqlite_preserves_buff_and_cooldown_against_game_time_on_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-timed-");
        try
        {
            var path = Path.Combine(root.FullName, "timed.sqlite");
            ulong account = OfflineCharacters.AccountId("timed");
            using var store = new SqliteCharacterStore(path);
            using var saves = new OfflineControlPlane(database: store);
            GatewayCharacters.Seed(saves, "timed", 92);
            GatewayCharacters.Learn(saves, 92, 4028);
            OnlinePlayer Enter(OnlineGame game, OfflineControlPlane plane)
            {
                game.Combat.ConfigureSkills(new GatewaySkillFixture(selfCooldown: 10));
                var player = new OnlinePlayer { AccountId = account, CharacterId = 92 };
                Check.True(game.Enter(player, plane.ReadSave("92")!, 60) != null);
                return player;
            }
            using (var game = new OnlineGame(saves))
            {
                var player = Enter(game, saves);
                Check.True(game.Cast(player, new(4028, 0), 60).Any(delivery => delivery.Message is SkillStart));
                game.Step(game.Time, 60);
                game.SaveSession(player);
                Check.Equal((ushort)6002, store.Read(92)!.Timing!.Buffs.Single().Group);
                Check.Equal(4028, store.Read(92)!.Timing!.Cooldowns.Single().Group);
            }
            using var reopenedStore = new SqliteCharacterStore(path);
            using var reopened = new OfflineControlPlane(database: reopenedStore);
            using var restored = new OnlineGame(reopened);
            var resumed = Enter(restored, reopened);
            Check.Equal((ushort)6002, resumed.ActiveStates.Values.Single().Group);
            Check.True(restored.Cast(resumed, new(4028, 0), 60).Any(delivery => delivery.Message is SkillRejected));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void sqlite_rollback_receipt_replay_revision_conflict_and_backup_restore()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-test-");
        try
        {
            var dbPath = Path.Combine(root.FullName, "test.sqlite");
            using var store = new SqliteCharacterStore(dbPath);
            using var saves = new OfflineControlPlane();
            GatewayCharacters.Seed(saves, "sqlite", 93);
            byte[] initial = saves.ReadSave("93")!;
            ulong owner = OfflineCharacters.AccountId("sqlite");
            var import = new CharacterWrite(93, owner, 0, Guid.NewGuid(), initial, new(1, 500), GameTick: 40);
            Check.Equal(new CharacterReceipt(1, false), store.Commit(import));
            Check.True(SqliteCharacterStore.MatchesV11(store.Read(93)!, initial));

            var moved = SavedLocation.RelocatePlayerSave(initial, 2, 2, [10, 20, 30]);
            var grant = SavedPlayerState.UpdateAttributes(moved, new Dictionary<int, int> { [35] = 500 });
            var operation = new CharacterWrite(93, owner, 1, Guid.NewGuid(), grant, GameTick: 80);
            try
            {
                store.Commit(operation, () => throw new IOException("injected before commit"));
                throw new Exception("expected rollback");
            }
            catch (IOException error) when (error.Message == "injected before commit") { }
            Check.Equal(1L, store.Read(93)!.Revision);
            Check.Equal(40L, store.GameTick());
            Check.Equal(new CharacterReceipt(2, false), store.Commit(operation));

            // Simulate a commit whose response was lost before the process restarted.
            using var secondWriter = new SqliteCharacterStore(dbPath);
            Check.Equal(new CharacterReceipt(2, true), secondWriter.Commit(operation));
            Check.Equal((int?)500, secondWriter.Read(93)!.Profile!.Money);
            try
            {
                secondWriter.Commit(operation with { OperationId = Guid.NewGuid(), Save = initial });
                throw new Exception("stale write accepted");
            }
            catch (CharacterConflictException) { }
            try
            {
                secondWriter.Commit(operation with { Save = initial });
                throw new Exception("same operation id accepted with changed payload");
            }
            catch (CharacterConflictException) { }
            Check.Equal(2L, secondWriter.Read(93)!.Revision);
            Check.Equal(80L, secondWriter.GameTick());

            string backup = Path.Combine(root.FullName, "consistent.sqlite");
            var newline = Environment.NewLine;
            Check.Equal((0, $"SQLite backup complete{newline}", ""), RunCharacterStore("backup", dbPath, backup));
            Check.Equal((1, "", $"backup destination already exists{newline}"), RunCharacterStore("backup", dbPath, backup));
            using var restored = new SqliteCharacterStore(backup);
            var snapshot = restored.Read(93)!;
            Check.True(SqliteCharacterStore.MatchesV11(snapshot, grant));
            Check.Equal(new CharacterResidence(1, 500), snapshot.Residence);
            Check.Equal(80L, restored.GameTick());
            Check.Equal(new CharacterReceipt(2, true), restored.Commit(operation));
            using var recoveredClock = new OfflineControlPlane(database: restored);
            Check.True(recoveredClock.GameTime >= .080 && recoveredClock.GameTime < 1.080);

            string export = Path.Combine(root.FullName, "export.v11.bin");
            string imported = Path.Combine(root.FullName, "import.sqlite");
            Check.Equal((0, $"character=93 revision=2{newline}", ""), RunCharacterStore("export-v11", backup, "93", export));
            string existing = Path.Combine(root.FullName, "existing.v11.bin");
            File.WriteAllText(existing, "keep");
            var refusedExport = RunCharacterStore("export-v11", backup, "93", existing);
            Check.Equal(1, refusedExport.ExitCode);
            Check.Equal("", refusedExport.Output);
            Check.Equal("keep", File.ReadAllText(existing));
            Check.True(SqliteCharacterStore.MatchesV11(snapshot, File.ReadAllBytes(export)));
            var importId = Guid.NewGuid().ToString();
            Check.Equal((0, $"character=93 revision=1 replayed=False{newline}", ""), RunCharacterStore("import-v11", imported, export, importId));
            Check.Equal((0, $"character=93 revision=1 replayed=True{newline}", ""), RunCharacterStore("import-v11", imported, export, importId));
            using var importedStore = new SqliteCharacterStore(imported);
            Check.True(SqliteCharacterStore.MatchesV11(importedStore.Read(93)!, grant));
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void sqlite_character_cli_reports_invalid_arguments_and_missing_database()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-cli-");
        try
        {
            var database = Path.Combine(root.FullName, "missing.sqlite");
            var destination = Path.Combine(root.FullName, "destination.sqlite");
            var newline = Environment.NewLine;
            const string usage = "character-store import-v11 <database> <save> <operation-guid> | export-v11 <database> <character-id> <save> | backup <database> <destination>";
            Check.Equal((1, "", usage + newline), RunCharacterStore("import-v11", database, destination, "invalid-guid"));
            Check.Equal((1, "", "character database does not exist" + newline), RunCharacterStore("backup", database, destination));
            Check.Equal(0, root.GetFiles().Length);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static async Task gateway_sqlite_restores_committed_location_after_restart()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-gateway-");
        try
        {
            var path = Path.Combine(root.FullName, "gateway.sqlite");
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            var options = GatewayRunner.ParseOptions(["--character-db", path, "--port", "0"]);
            using (var app = new GatewayApplication(options))
            {
                using (var seedStore = new SqliteCharacterStore(path))
                using (var seedPlane = new OfflineControlPlane(database: seedStore))
                    GatewayCharacters.Seed(seedPlane, "walplayer", 94);
                await using var host = new NativeGatewayHost(app.Server);
                host.Start();
                await using var client = new NativeGatewayClient("127.0.0.1", host.BoundPort);
                await client.ConnectAsync(1, ct: timeout.Token);
                await Phase4dGatewayNetworkTests.EnterWorldAsync(client, "walplayer", 94);
                await client.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(11, 0, 13, 1), timeout.Token);
                await client.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection(), timeout.Token);
                _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(4), timeout.Token);
            }
            using (var app = new GatewayApplication(options))
            {
                await using var host = new NativeGatewayHost(app.Server);
                host.Start();
                await using var client = new NativeGatewayClient("127.0.0.1", host.BoundPort);
                await client.ConnectAsync(2, ct: timeout.Token);
                await Phase4dGatewayNetworkTests.EnterWorldAsync(client, "walplayer", 94);
                Check.Equal(new Vec3F(11, 0, 13), app.Server.Sessions[client.ServerSlot].Position);
            }
            Check.Equal(1, root.GetFiles("*.sqlite").Length);
            Check.Equal(0, root.GetFiles("*.v11.bin").Length);
        }
        finally { root.Delete(true); }
    }
}
