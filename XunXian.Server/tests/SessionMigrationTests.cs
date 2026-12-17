using XunXian.Core;
using XunXian.Gateway.Server;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Gameplay.Skills;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class SessionMigrationTests
{
    [Test]
    static async Task world_loop_prepares_under_lock_and_sends_after_release()
    {
        var saves = new OfflineControlPlane();
        GatewayCharacters.Seed(saves, "walker", 80);
        GatewayCharacters.Seed(saves, "viewer", 81);
        using var game = new OnlineGame(saves, now: () => 10) { DisconnectRetentionSeconds = 0 };
        var player = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("walker"), CharacterId = 80 };
        var observer = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("viewer"), CharacterId = 81 };
        Check.True(game.Enter(player, saves.ReadSave("80")!, 60) != null);
        Check.True(game.Enter(observer, saves.ReadSave("81")!, 60) != null);
        int actor = player.AutoId;
        game.Disconnect(player, player.SessionEpoch, interrupted: true);

        using var stop = new CancellationTokenSource(TimeSpan.FromSeconds(5));
        var received = new TaskCompletionSource<(bool PrepareHeld, bool SendHeld, IReadOnlyList<WorldDelivery> Deliveries)>(
            TaskCreationOptions.RunContinuationsAsynchronously);
        var loop = game.RunAsync(60,
            deliveries => (PrepareHeld: game.SyncRoot.IsHeldByCurrentThread, Deliveries: deliveries),
            (batch, _) =>
            {
                received.TrySetResult((batch.PrepareHeld, game.SyncRoot.IsHeldByCurrentThread, batch.Deliveries));
                return Task.CompletedTask;
            }, stop.Token);
        try
        {
            var result = await received.Task.WaitAsync(stop.Token);
            Check.True(result.PrepareHeld, "prepare must run under SyncRoot");
            Check.True(!result.SendHeld, "send must run outside SyncRoot");
            var delivery = result.Deliveries.Single();
            Check.Equal(observer, delivery.Target);
            Check.Equal(new CharacterOutOfSight((ushort)actor), delivery.Message);
        }
        finally
        {
            stop.Cancel();
            await loop;
        }
    }

    [Test]
    static async Task world_loop_without_udp_publishes_disconnect_after_save_retries()
    {
        var root = Directory.CreateTempSubdirectory("xx-world-loop-");
        try
        {
            double time = 10;
            var saves = new OfflineControlPlane(root.FullName);
            GatewayCharacters.Seed(saves, "walker", 80);
            GatewayCharacters.Seed(saves, "viewer", 81);
            using var game = new OnlineGame(saves, now: () => Volatile.Read(ref time)) { DisconnectRetentionSeconds = 2 };
            var player = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("walker"), CharacterId = 80 };
            var observer = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("viewer"), CharacterId = 81 };
            var original = saves.ReadSave("80")!;
            Check.True(game.Enter(player, original, 60) != null);
            Check.True(game.Enter(observer, saves.ReadSave("81")!, 60) != null);
            player.MoveTo(new(8, 0, 5), 1);
            int actor = player.AutoId;
            Check.Equal(0, game.Disconnect(player, player.SessionEpoch, interrupted: true).Count);
            Check.Equal(0, game.Step(11, 60).Count);
            Check.True(player.InWorld);
            var blocked = root.CreateSubdirectory("80.tmp");
            Check.Equal(0, game.Step(12, 60).Count);
            Check.True(player.InWorld && game.Sight.Sees(observer.CharacterId, actor));
            Check.True(original.SequenceEqual(saves.ReadSave("80")!));
            blocked.Delete();
            Check.Equal(0, game.Step(12, 60).Count);

            using var stop = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            var received = new TaskCompletionSource<IReadOnlyList<WorldDelivery>>(TaskCreationOptions.RunContinuationsAsynchronously);
            Task Publish(IReadOnlyList<WorldDelivery> deliveries, CancellationToken _)
            {
                received.TrySetResult(deliveries);
                return Task.CompletedTask;
            }
            var loop = game.RunAsync(60, Publish, stop.Token);
            try
            {
                try { _ = game.RunAsync(60, Publish, stop.Token); throw new Exception("expected second driver to be rejected"); }
                catch (InvalidOperationException) { }
                Volatile.Write(ref time, 13);
                var delivery = (await received.Task.WaitAsync(stop.Token)).Single();
                Check.Equal(observer, delivery.Target);
                Check.Equal(new CharacterOutOfSight((ushort)actor), delivery.Message);
            }
            finally
            {
                stop.Cancel();
                await loop;
            }
            Check.True(!player.InWorld);
            var reloaded = new OnlinePlayer { AccountId = player.AccountId, CharacterId = player.CharacterId };
            Check.True(game.Enter(reloaded, saves.ReadSave("80")!, 60) != null);
            Check.Equal(new Vec3F(8, 0, 5), reloaded.Position);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void requesting_exit_in_combat_waits_and_only_delivers_success_after_save()
    {
        double time = 10;
        var saves = new OfflineControlPlane();
        GatewayCharacters.Seed(saves, "fighter", 80);
        using var game = new OnlineGame(saves, now: () => time) { CombatExitSeconds = 2 };
        var player = new OnlinePlayer { AccountId = OfflineCharacters.AccountId("fighter"), CharacterId = 80 };
        Check.True(game.Enter(player, saves.ReadSave("80")!, 60) != null);
        player.InFight = true;
        player.MoveTo(new(11, 0, 12), 1);
        Check.Equal(0, game.RequestExit(player).Count);
        Check.True(game.Step(++time, 60).All(eventData => eventData.Message is not GmsEndGameReply));
        Check.True(player.InWorld);
        Check.True(game.Step(++time, 60).Any(eventData => eventData.Message is GmsEndGameReply { Ok: true }));
        Check.True(!player.InWorld);
        Check.Equal(11f, (float)SaveDocument.Parse(saves.ReadSave("80")!).Scalar(1)!);
    }

    [Test]
    static void account_character_allocation_caps_legacy_slots_at_five()
    {
        var saves = new OfflineControlPlane();
        var accounts = new OfflineCharacters(saves);
        ulong account = OfflineCharacters.AccountId("capacity");
        for (int i = 0; i < 5; i++)
        {
            ulong id = accounts.Allocate(account)!.Value;
            GatewayCharacters.Seed(saves, "capacity", id);
        }
        Check.Equal(5, accounts.Owned(account).Distinct().Count());
        Check.True(accounts.Allocate(account) == null);
        Check.Equal(0, accounts.Owned(OfflineCharacters.AccountId("other")).Length);
    }

    [Test]
    static void configured_travel_preserves_residence_and_rolls_back_before_sight_changes()
    {
        var root = Directory.CreateTempSubdirectory("xx-travel-");
        try
        {
            var saves = new OfflineControlPlane(root.FullName);
            var game = new OnlineGame(saves)
            {
                Lines = new([new(1, new(1, 1), "西线"), new(2, new(2, 1), "东线", Maps: [1])], 1,
                    [new(1, 1, 1, new(0, 0, 0), 5, 2, 1, new(1, 0, 1)),
                     new(2, 2, 1, new(1, 0, 1), 5, 1, 1, new(0, 0, 0))])
            };
            OnlinePlayer Enter(string account, ulong id, byte? selected = null)
            {
                GatewayCharacters.Seed(saves, account, id);
                var p = new OnlinePlayer { AccountId = OfflineCharacters.AccountId(account), CharacterId = id };
                Check.True(game.Enter(p, saves.ReadSave(id.ToString())!, 30, selected) != null);
                return p;
            }
            var player = Enter("traveller", 81);
            var local = Enter("local", 82);
            var otherLine = Enter("other", 83, 2);
            Check.True(game.Sight.Sees(player.CharacterId, local.AutoId));
            Check.True(!game.Sight.Sees(player.CharacterId, otherLine.AutoId));
            Check.True(!game.SetGuild(player, 10, new(2, 1)));
            Check.True(game.SetGuild(player, 10, new(1, 1)));
            Check.Equal(0, game.Travel(player, 1, 30, changeHome: true).Count);

            var original = saves.ReadSave("81")!;
            var blocked = root.CreateSubdirectory("81.tmp");
            int previousId = player.AutoId;
            try { game.Travel(player, 1, 30); throw new Exception("expected storage failure"); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
            Check.Equal(previousId, player.AutoId);
            Check.Equal(1, player.GzsIndex);
            Check.True(game.Sight.Sees(local.CharacterId, player.AutoId));
            Check.True(original.SequenceEqual(saves.ReadSave("81")!));
            blocked.Delete();

            var visit = game.Travel(player, 1, 30);
            Check.True(visit.Any(d => d.Target == local && d.Message is CharacterOutOfSight));
            Check.True(visit.Any(d => d.Target == otherLine && d.Message is PlayerCreate));
            Check.Equal(2, player.GzsIndex);
            Check.Equal(new LineKey(1, 1), game.Home(player)!.Value);
            Check.True(game.Sight.Sees(otherLine.CharacterId, player.AutoId));
            Check.True(game.Travel(player, 2, 30).Count > 0);
            Check.True(game.SetGuild(player, null));
            Check.True(game.Travel(player, 1, 30, changeHome: true).Count > 0);
            Check.Equal(new LineKey(2, 1), game.Home(player)!.Value);
            Check.Equal((byte)2, (byte)SaveDocument.Parse(saves.ReadSave("81")!).Scalar(36)!);
        }
        finally { root.Delete(true); }
    }

    [Test]
    static async Task reconnect_keeps_damage_and_fences_superseded_udp_connection()
    {
        var saves = new OfflineControlPlane();
        GatewayCharacters.Seed(saves, "returning", 91);
        double time = 10;
        using var game = new OnlineGame(saves, now: () => Volatile.Read(ref time)) { CombatExitSeconds = 2 };
        var server = new NativeGatewayServer(game);
        await using var host = new NativeGatewayHost(server);
        host.Start();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        await using var old = new NativeGatewayClient("127.0.0.1", host.BoundPort);
        await old.ConnectAsync(11, ct: timeout.Token);
        await Phase4dGatewayNetworkTests.EnterWorldAsync(old, "returning", 91);
        var previous = server.Sessions[old.ServerSlot];
        var player = previous.Player;
        int oldId = player.AutoId;
        long oldEpoch = player.SessionEpoch;
        lock (game.SyncRoot)
        {
            Check.Equal(0, game.Disconnect(player, oldEpoch, interrupted: true).Count);
            Check.True(player.InWorld);
            Check.Equal(123, player.TakeDamage(123, 1, saves.ReadSave("91")!, blob => saves.WriteSave("91", blob)));
        }

        await using var current = new NativeGatewayClient("127.0.0.1", host.BoundPort);
        await current.ConnectAsync(12, ct: timeout.Token);
        await Phase4dGatewayNetworkTests.EnterWorldAsync(current, "returning", 91);
        var attached = server.Sessions[current.ServerSlot];
        Check.True(ReferenceEquals(player, attached.Player));
        Check.Equal(oldId, attached.AutoId);
        Check.Equal(877, attached.CombatHealth);
        Check.True(!previous.InWorld && attached.InWorld);
        game.Disconnect(player, oldEpoch, interrupted: false);
        Check.True(attached.InWorld);
        await old.CloseAsync();
        var late = server.Handlers.DispatchChannel(previous, 0, NativeAppCodecs.WrapClientRoute(
            NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(99, 0, 0, 1)), server.Sessions.Values);
        Check.Equal(0, late.Count);
        Check.Equal(0f, attached.Position.X);

        lock (game.SyncRoot)
        {
            Check.True(!server.Sessions.ContainsKey(old.ServerSlot));
            Check.Equal(attached.Player.SessionEpoch, attached.WorldEpoch);
            attached.Player.InFight = true;
            attached.SelectedLineIndex = 1;
            attached.PendingStartTransactionId = 7;
        }

        var messageTimeout = TimeSpan.FromSeconds(3);
        await current.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection(), timeout.Token);
        await current.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(11, 0, 13, 1), timeout.Token);
        while (true)
        {
            lock (game.SyncRoot)
                if (attached.Position == new Vec3F(11, 0, 13)) break;
            await Task.Delay(10, timeout.Token);
        }
        lock (game.SyncRoot)
        {
            Check.True(attached.InWorld);
            Check.Equal(attached.Player.SessionEpoch, attached.WorldEpoch);
            Check.Equal<ulong?>(91, attached.SelectedCharacterId);
            Check.Equal<byte?>(1, attached.SelectedLineIndex);
            Check.Equal(7, attached.PendingStartTransactionId);
        }

        Volatile.Write(ref time, 13);
        var (_, endReply) = await current.ReceiveAppMessageAsync(messageTimeout, timeout.Token);
        Check.True(NativeAppCodecs.DecodeGmsEndGameReply(endReply));
        lock (game.SyncRoot)
        {
            Check.True(!attached.InWorld && game.Players.Count == 0);
            Check.Equal(0L, attached.WorldEpoch);
            Check.Equal<ulong?>(null, attached.SelectedCharacterId);
            Check.Equal<byte?>(null, attached.SelectedLineIndex);
            Check.Equal(0, attached.PendingStartTransactionId);
        }

        await current.CloseAsync();
        while (true)
        {
            lock (game.SyncRoot)
            {
                if (!server.Sessions.ContainsKey(current.ServerSlot))
                {
                    Check.Equal(PeerHandshakeState.Closed, attached.HandshakeState);
                    Check.Equal(0, server.Sessions.Count);
                    break;
                }
            }
            await Task.Delay(10, timeout.Token);
        }
    }
}
