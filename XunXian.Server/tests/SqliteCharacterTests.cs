using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;

namespace Server;

static class SqliteCharacterTests
{
    [Test]
    static void sqlite_rollback_receipt_replay_revision_conflict_and_backup_restore()
    {
        var root = Directory.CreateTempSubdirectory("xx-wal-test-");
        try
        {
            var dbPath = Path.Combine(root.FullName, "test.sqlite");
            var store = new SqliteCharacterStore(dbPath);
            var saves = new OfflineControlPlane();
            GatewayCharacters.Seed(saves, "sqlite", 93);
            byte[] initial = saves.ReadSave("93")!;
            ulong owner = OfflineCharacters.AccountId("sqlite");
            var import = new CharacterWrite(93, owner, 0, Guid.NewGuid(), initial, new(1, 500), GameTick: 40);
            Check.Equal(new CharacterReceipt(1, false), store.Commit(import));
            Check.True(initial.SequenceEqual(store.Read(93)!.Save));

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
            var secondWriter = new SqliteCharacterStore(dbPath);
            Check.Equal(new CharacterReceipt(2, true), secondWriter.Commit(operation));
            Check.Equal(500, SaveDocument.Parse(secondWriter.Read(93)!.Save).Cells(10)[35]);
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
            store.BackupTo(backup);
            var restored = new SqliteCharacterStore(backup);
            var snapshot = restored.Read(93)!;
            Check.True(snapshot.Save.SequenceEqual(grant));
            Check.Equal(new CharacterResidence(1, 500), snapshot.Residence);
            Check.Equal(80L, restored.GameTick());
            Check.Equal(new CharacterReceipt(2, true), restored.Commit(operation));
            var recoveredClock = new OfflineControlPlane(database: restored);
            Check.True(recoveredClock.GameTime >= .080 && recoveredClock.GameTime < 1.080);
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
                GatewayCharacters.Seed(app.Server.ControlPlane, "walplayer", 94);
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
