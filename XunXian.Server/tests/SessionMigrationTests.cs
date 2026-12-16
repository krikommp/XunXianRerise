using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class SessionMigrationTests
{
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
        var server = new NativeGatewayServer(saves);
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
        Check.True(server.Handlers.Game.Hold(player, oldEpoch, 60));
        Check.Equal(123, player.TakeDamage(123, 1, saves.ReadSave("91")!, blob => saves.WriteSave("91", blob)));

        await using var current = new NativeGatewayClient("127.0.0.1", host.BoundPort);
        await current.ConnectAsync(12, ct: timeout.Token);
        await Phase4dGatewayNetworkTests.EnterWorldAsync(current, "returning", 91);
        var attached = server.Sessions[current.ServerSlot];
        Check.True(ReferenceEquals(player, attached.Player));
        Check.Equal(oldId, attached.AutoId);
        Check.Equal(877, attached.CombatHealth);
        Check.True(!previous.InWorld && attached.InWorld);
        Check.True(!server.Handlers.Game.Hold(player, oldEpoch, 0));
        await old.CloseAsync();
        var late = server.Handlers.DispatchChannel(previous, 0, NativeAppCodecs.WrapClientRoute(
            NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(99, 0, 0, 1)), server.Sessions.Values);
        Check.Equal(0, late.Count);
        Check.Equal(0f, attached.Position.X);
    }
}
