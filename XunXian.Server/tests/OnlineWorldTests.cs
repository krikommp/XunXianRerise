using XunXian.Core;
using XunXian.Gameplay.Inventory;
using XunXian.Resources.Tables;
using XunXian.Gateway.Server;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Protocol;
using XunXian.Gateway.Transport;
using XunXian.Gameplay.Skills;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;
using System.Buffers.Binary;

namespace Server;

static class OnlineWorldTests
{
    [Test]
    static void runtime_two_players_approach_kill_loot_and_see_respawn_without_udp()
    {
        double now = 100;
        var saves = new OfflineControlPlane();
        var game = new OnlineGame(saves, now: () => now, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();
        game.Combat.ConfigureSkills(new GatewaySkillFixture());
        OnlinePlayer Enter(string account, ulong id, float x)
        {
            GatewayCharacters.Seed(saves, account, id, x, 10);
            GatewayCharacters.Learn(saves, id, 4002);
            var player = new OnlinePlayer { CharacterId = id, AccountId = OfflineCharacters.AccountId(account) };
            Check.True(game.Enter(player, saves.ReadSave(id.ToString())!, 60) != null);
            return player;
        }
        var attacker = Enter("fighter", 101, 1);
        var witness = Enter("witness", 102, 10);
        var npc = game.Combat.World.Npcs.Single();
        Check.True(game.Sight.Sees(attacker.CharacterId, witness.AutoId) && attacker.VisibleNpcs.Contains(npc.ObjectId));
        Check.True(witness.VisibleNpcs.Contains(npc.ObjectId));
        Check.True(game.Cast(attacker, new(4002, (ushort)npc.ObjectId), 60).Any(d => d.Message is GroundMovement { Mode: 1 }));
        var before = attacker.Position;

        now += .21;
        var approach = attacker.SkillApproach!;
        var reported = approach.Motion.Predict(now, attacker.AutoId);
        Check.True(reported.X > before.X);
        long lastUpdate = approach.Motion.LastUpdate;
        var report = new MovementIntent(true, false, reported, attacker.AreaId, Predicted: true);
        game.Move(attacker, report, 60);
        game.Move(attacker, report, 60);
        Check.Equal(before, attacker.Position);
        Check.Equal(lastUpdate, approach.Motion.LastUpdate);
        game.Step(now, 60);
        Check.Equal(reported.X, attacker.Position.X);
        Check.Equal(0, game.Step(now, 60).Count);

        now += 1;
        var result = game.Step(now, 60);
        Check.True(!npc.Alive);
        Check.True(result.Any(d => d.Target == attacker && d.Message is CharacterDeath));
        Check.True(result.Any(d => d.Target == witness && d.Message is CharacterDeath));
        Check.True(result.Any(d => d.Target == attacker && d.Message is LootSlot));
        Check.True(result.All(d => d.Target != witness || d.Message is not LootSlot));
        Check.Equal(487, attacker.CombatMana);
        Check.Equal(0, game.OpenLoot(witness, (ushort)npc.ObjectId).Count);
        Check.True(game.OpenLoot(attacker, (ushort)npc.ObjectId).Any(d => d.Message is LootDialog));
        Check.True(game.TakeLoot(attacker).Any(d => d.Message is LootSlot));
        Check.Equal(0, game.TakeLoot(attacker).Count);
        Check.Equal(10, SaveDocument.Parse(saves.ReadSave("101")!).Cells(10)[35]);

        now += 1;
        result = game.Step(now, 60);
        Check.True(result.Count(d => d.Message is CharacterOutOfSight left && left.ObjectAutoId == npc.ObjectId) == 2);
        now += 2;
        result = game.Step(now, 60);
        var fresh = game.Combat.World.Npcs.Single();
        Check.Equal(npc.Spawn.Generation + 1, fresh.Spawn.Generation);
        Check.True(fresh.ObjectId != npc.ObjectId && fresh.Alive);
        Check.Equal(2, result.Count(d => d.Message is NpcCreate created && created.ObjectAutoId == fresh.ObjectId));
    }

    [Test]
    static void online_death_and_revival_commit_before_visibility()
    {
        var plane = new OfflineControlPlane(null);
        GatewayCharacters.Seed(plane, "owner", 42);
        byte[] save = plane.ReadSave("42")!;
        var player = new OnlinePlayer();
        player.Restore(save, null);
        player.MoveTo(new(7, 8, 9), 1);
        static void Reject(byte[] _) => throw new IOException("write failure");
        try { player.TakeDamage(1200, 12, save, Reject); throw new Exception("expected failure"); }
        catch (IOException) { }
        Check.Equal(1000, player.CombatHealth);
        Check.Equal((ushort)0, player.DeadAreaId);
        Check.Equal(1000, player.TakeDamage(1200, 12, save, blob => save = blob));
        var fallen = new OnlinePlayer();
        fallen.Restore(save, null);
        Check.Equal(player.Position, fallen.Position);
        Check.Equal(0, fallen.CombatHealth);
        Check.Equal((ushort)12, fallen.DeadAreaId);
        var portal = new Vec3F(1, 2, 3);
        try { player.Revive(portal, 2, save, Reject); throw new Exception("expected failure"); }
        catch (IOException) { }
        Check.Equal(fallen.Position, player.Position);
        Check.Equal(0, player.CombatHealth);
        Check.Equal((ushort)12, player.DeadAreaId);
        Check.True(player.Revive(portal, 2, save, blob => save = blob));
        Check.True(!player.Revive(portal, 2, save, Reject));
        fallen.Restore(save, null);
        Check.Equal(portal, fallen.Position);
        Check.Equal(200, fallen.CombatHealth);
        Check.Equal((ushort)0, fallen.DeadAreaId);
    }

    [Test]
    static void transfer_rollback_replay_and_reconnect()
    {
        var root = Directory.CreateTempSubdirectory();
        try
        {
            var plane = new OfflineControlPlane(root.FullName);
            GatewayCharacters.Seed(plane, "owner", 42);
            var player = new OnlinePlayer { CharacterId = 42, AccountId = OfflineCharacters.AccountId("owner"),
                SceneId = 1, GzsIndex = 1 };
            var original = plane.ReadSave("42")!;
            using var origin = new SavedScene(Path.Combine(root.FullName, "origin"), new(1, 1, 60), 1);
            player.Join(origin, original);
            player.MoveTo(new(1, 2, 3), 1);
            var path = Path.Combine(root.FullName, "next");
            using (var next = new SavedScene(path, new(2, 1, 60), 1))
            {
                try
                {
                    player.Transfer(next, 2, new(4, 5, 6), original, _ => throw new IOException("write failure"));
                    throw new Exception("write should fail");
                }
                catch (IOException) { }
                Check.Equal(1, player.SceneId);
                Check.Equal(new Vec3F(1, 2, 3), player.Position);
                Check.True(plane.ReadSave("42")!.SequenceEqual(original));
                player.Transfer(next, 2, new(7, 8, 9), original, blob => plane.WriteSave("42", blob));
                player.Detach();
            }
            using var replay = new SavedScene(path, new(2, 1, 60), 1);
            player.Join(replay, plane.ReadSave("42")!);
            player.MoveTo(new(8, 9, 10), 1);
            Check.Equal(10f, (float)SaveDocument.Parse(replay.Snapshot(player.SceneMember!)).Scalar(3)!);
            player.Detach();
        }
        finally { root.Delete(true); }
    }

    [Test]
    static void observers_follow_movement_leave_transfer_and_reconnect()
    {
        var plane = new OfflineControlPlane();
        using var game = new OnlineGame(plane);
        var server = new NativeGatewayServer(game);
        var handlers = server.Handlers;
        GatewayPeerSession Login(int slot, string account, ulong id)
        {
            var peer = new GatewayPeerSession(slot) { HandshakeState = PeerHandshakeState.Established };
            server.Sessions.Add(slot, peer);
            var peers = server.Sessions.Values;
            handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq(account, "pw")), peers, 20);
            handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsSelectCharReq((long)id)), peers, 20);
            handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsStartGameReq()), peers, 20);
            handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsConfirmStartReq(peer.PendingStartTransactionId)), peers, 20);
            Check.True(peer.InWorld);
            return peer;
        }
        GatewayCharacters.Seed(plane, "alpha", 1);
        GatewayCharacters.Seed(plane, "beta", 2);
        GatewayCharacters.Seed(plane, "gamma", 3, 100);
        var a = Login(1, "alpha", 1);
        var b = Login(2, "beta", 2);
        var c = Login(3, "gamma", 3);
        Check.True(server.Handlers.Game.Sight.Sees(a.CharacterId, b.AutoId) && server.Handlers.Game.Sight.Sees(b.CharacterId, a.AutoId));
        var old = b.AutoId;
        var transfer = GatewayPacketHandlers.Deliver(game.Transfer(b.Player, 2, new(0, 1, 0), 20), server.Sessions.Values);
        Check.True(transfer.Any(d => d.Target == a && NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0x80));
        Check.True(!server.Handlers.Game.Sight.Sees(a.CharacterId, old) && !server.Handlers.Game.Sight.Sees(a.CharacterId, c.AutoId));
        Check.True(!server.Handlers.Game.Sight.Sees(b.CharacterId, a.AutoId));
        game.Transfer(b.Player, 1, new(3, 1, 0), 20);
        Check.True(server.Handlers.Game.Sight.Sees(a.CharacterId, b.AutoId));
        var previous = b.AutoId;
        handlers.DispatchChannel(b, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection()), server.Sessions.Values);
        server.Sessions.Remove(2);
        var again = Login(2, "beta", 2);
        Check.True(again.AutoId != previous && !server.Handlers.Game.Sight.Sees(a.CharacterId, previous));
        Check.True(server.Handlers.Game.Sight.Sees(a.CharacterId, again.AutoId));
        Check.Equal(new Vec3F(3, 1, 0), again.Position);
    }

    [Test]
    static void missing_drop_table_still_removes_and_respawns_npc()
    {
        var world = new OnlineWorld
        {
            Maps = new FieldMapFixture(_ => throw new FileNotFoundException("table 49 missing", "pool.txt"))
        };
        world.Enter(1, 1);
        var player = new OnlinePlayer { AutoId = world.Allocate(), CharacterId = 3, SceneId = 1, GzsIndex = 1, Position = new(10, 50, 10) };
        var npc = world.Npcs.Single();
        world.SyncSight(player, 60);
        var save = SaveWriter.EncodePlayerSave(3, 1, "owner");
        world.Defeat(npc, 1, player, () => save);
        Check.True(!npc.Alive);
        Check.Equal(0, npc.Drops.Length);
        Check.True(world.OpenLoot(player, npc.ObjectId, save) == null);
        world.Tick(2, (_, _) => []);
        Check.True(npc.CorpseRemoved);
        world.Tick(4, (_, _) => []);
        var replacement = world.Npcs.Single();
        Check.True(replacement.Alive && replacement.ObjectId != npc.ObjectId);
        Check.Equal(npc.Actor.Generation + 1, replacement.Actor.Generation);
    }

    [Test]
    static void loot_requires_owner_and_range_and_survives_write_failure()
    {
        var world = new OnlineWorld { Maps = new FieldMapFixture() };
        world.Enter(1, 1);
        var player = new OnlinePlayer { AutoId = world.Allocate(), CharacterId = 3, SceneId = 1, GzsIndex = 1, Position = new(10, 50, 10) };
        var npc = world.Npcs.Single();
        npc.Observers.Add(player.AutoId);
        var save = SaveWriter.EncodePlayerSave(3, 1, "owner");
        world.Defeat(npc, 1, player, () => save);
        player.CharacterId = 2;
        Check.True(world.OpenLoot(player, npc.ObjectId, save) == null);
        player.CharacterId = 3;
        player.Position = new(25, 0, 25);
        Check.True(world.OpenLoot(player, npc.ObjectId, save) == null);
        player.Position = new(10, 50, 10);
        try
        {
            world.Collect(player, npc.ObjectId, save, _ => throw new IOException("write failure"), 2);
            throw new Exception("expected write failure");
        }
        catch (IOException) { }
        Check.Equal(1, npc.Drops.Length);
        Check.Equal(1, world.Collect(player, npc.ObjectId, save, updated => save = updated, 2.1).Length);
        Check.Equal(10, SaveDocument.Parse(save).Cells(10)[35]);
        Check.Equal(0, world.Collect(player, npc.ObjectId, save, _ => throw new Exception("duplicate"), 4).Length);
    }

    [Test]
    static void original_motion_broadcasts_and_reenters_sight_on_ground()
    {
        double now = 100;
        var plane = new OfflineControlPlane();
        using var game = new OnlineGame(plane, now: () => now);
        var server = new NativeGatewayServer(game);
        var combat = game.Combat;
        combat.World.Maps = new FieldMapFixture();
        combat.ConfigureSkills(new GatewaySkillFixture());
        combat.World.Enter(1, 1);
        var npc = combat.World.Npcs.Single();
        var peers = new[] { 1, 2 }.Select(i => new GatewayPeerSession(i)
        {
            CharacterId = (ulong)i, AccountId = (ulong)i, OriginalClient = true,
            HandshakeState = PeerHandshakeState.Established
        }).ToArray();
        foreach (var peer in peers)
        {
            GatewayCharacters.Seed(plane, $"hero{peer.AccountId}", peer.CharacterId, 10, 10);
            peer.AccountId = OfflineCharacters.AccountId($"hero{peer.AccountId}");
            peer.Player.UsesNativeWorldFeatures = peer.OriginalClient;
            Check.True(server.Handlers.Game.Enter(peer.Player, plane.ReadSave(peer.CharacterId.ToString())!, 5) != null);
        }
        GatewayPacketHandlers.Deliver(game.Step(now, 5), peers);
        var a = peers[0];
        var b = peers[1];
        var route = NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs,
            NativeAppCodecs.EncodeWorldMove(20, 0, 10, npc.NavId));
        var move = server.Handlers.DispatchChannel(a, 0, route, peers, 5);
        Check.True(move.Any(d => d.Target == a && NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0x81));
        GatewayPacketHandlers.Deliver(game.Step(++now, 5), peers);
        Check.True(a.Position.X > 10 && a.Position.X < 20);
        now += 2;
        GatewayPacketHandlers.Deliver(game.Step(now, 5), peers);
        Check.Equal(new Vec3F(20, 70, 10), a.Position);
        Check.True(!npc.Observers.Contains(a.AutoId) && npc.Observers.Contains(b.AutoId));
        var back = NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs,
            NativeAppCodecs.EncodeWorldMove(10, 0, 10, npc.NavId));
        server.Handlers.DispatchChannel(a, 0, back, peers, 5);
        var entered = GatewayPacketHandlers.Deliver(game.Step(++now, 5), peers);
        Check.True(entered.Any(d => d.Target == b && NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0xB4));
        Check.True(server.Handlers.Game.Sight.Sees(a.CharacterId, b.AutoId) && server.Handlers.Game.Sight.Sees(b.CharacterId, a.AutoId));
        Check.Equal(2, npc.Observers.Count);
        GatewayPacketHandlers.Deliver(game.Step(++now, 5), peers);
        Check.True(a.Player.Walk == null);
    }

    internal static void Verify(string root)
    {
        string saveRoot = Path.Combine(root, "gateway-test-saves");
        var saves = new OfflineControlPlane(saveRoot);
        var opts = GatewayRunner.ParseOptions(["--dpk", Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!,
            "--scene-id", "300", "--scenes", root, "--saves", saveRoot]);
        using var app = new GatewayApplication(opts);
        var server = app.Server;
        var combat = app.Game.Combat;
        var world = combat.World;
        Check.True(world.Npcs.Count > 0);
        world.Enter(300, 1);
        var actors = world.Npcs.ToArray();
        Console.WriteLine($"SCENE actors={actors.Length} combat={actors.Count(n => n.Attackable)}");
        Check.True(actors.Length >= 47);
        Check.True(actors.All(n => n.NavId != 0 && n.SceneId == 300 && n.Line == 1));
        world.Enter(300, 1);
        Check.Equal(actors.Length, world.Npcs.Count);
        world.Enter(300, 2);
        Check.Equal(world.Npcs.Count, world.Npcs.Select(n => (n.SceneId, n.Line, n.ObjectId)).Distinct().Count());
        Check.Equal(actors.Length, world.NpcsInScene(300, 2).Count);
        var target = actors.First(n => n.Attackable && n.RespawnSeconds > 0 &&
            world.Maps!.Load(300).Navigation.ResolveEntry(new RefreshMarker("entry", n.Position.X, n.Position.Y, n.Position.Z, "0")) != null);
        var clients = new[] { 1, 2 }.Select(slot => new GatewayPeerSession(slot)
        {
            HandshakeState = PeerHandshakeState.Established, OriginalClient = true
        }).ToArray();
        var tables = ResourceCatalog.Read(opts.DpkPath!).OpenTableManager([StarterInventory.BoxTable,
            KnownTableIds.Item, KnownTableIds.Model, KnownTableIds.Career, KnownTableIds.GlobalSetting]);
        app.Game.Characters.Setup = NewCharacterSetup.FromTables(300, target.Position, tables);
        app.Game.Lines = new([new(1, new(1, 1), "贪狼", Maps: [300]), new(2, new(2, 1), "破军", Maps: [300]),
            new(3, new(2, 2), "测试线", Maps: [133])], 1);
        var newcomer = new OnlinePlayer();
        app.Game.ResolveLoginCharacter(newcomer, CharacterDirectory.AccountId("newcomer"), null);
        Check.True(app.Game.CreateLobbyCharacter(newcomer, 1, "绑定入口", 2, 4, 3) == null);
        Check.True(app.Game.CreateLobbyCharacter(newcomer, null, "禁止地图", 3, 4, 3) == null);
        var newCharacter = app.Game.CreateLobbyCharacter(newcomer, null, "破军角色", 2, 4, 3);
        Check.True(newCharacter != null);
        var newSave = saves.ReadSave(newCharacter!.CharacterId.ToString())!;
        Check.Equal((byte)2, (byte)SaveDocument.Parse(newSave).Scalar(36)!);

        var first = new List<XunXian.Gateway.Handlers.OutboundDelivery>();
        foreach (var peer in clients)
        {
            var account = $"member{peer.PeerSlot}";
            void Send(byte[] body) => first.AddRange(server.Handlers.DispatchChannel(peer, 0,
                NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, body), clients, 60));
            Send(NativeAppCodecs.EncodeGmsLoginReq(account, "pw"));
            Send(NativeAppCodecs.EncodeGmsCharInfoReq());
            var id = peer.CharacterId;
            Check.True(saves.ReadSave(id.ToString()) == null);
            var name = System.Text.Encoding.ASCII.GetBytes(account);
            Send([0x04, 0x03, (byte)name.Length, .. name, 3, 4, 0, 0, 0, 1]);
            Check.True(first.Any(d => d.Target == peer && NativeAppCodecs.EncodeServerMessage(d.Message).AsSpan().SequenceEqual(
                new byte[] { 0x70, 4, 3, 0 })));
            var createdSave = app.Game.Characters.Read(OfflineCharacters.AccountId(account), id);
            Check.True(createdSave != null);
            Check.Equal(account, peer.CharacterName);
            Check.Equal(4, peer.Player.Appearance.Model);
            Check.Equal(3, peer.Player.Appearance.Career);
            Send(NativeAppCodecs.EncodeGmsSelectCharReq((long)id));
            Send([0x08, 1]);
            Send(NativeAppCodecs.EncodeGmsStartGameReq());
            Send(NativeAppCodecs.EncodeGmsConfirmStartReq(peer.PendingStartTransactionId));
            Check.True(peer.InWorld);
            Check.Equal(300, peer.SceneId);
            Check.True(peer.Player.Navigation != null && peer.AreaId != 0);
        }
        Check.True(server.Handlers.Game.Sight.Sees(clients[0].CharacterId, clients[1].AutoId) &&
            server.Handlers.Game.Sight.Sees(clients[1].CharacterId, clients[0].AutoId));
        foreach (var client in clients)
        {
            var creation = first.Single(d => d.Target == client && d.Message is NpcCreate npc && npc.ObjectAutoId == target.ObjectId);
            var create = NativeAppCodecs.EncodeServerMessage(creation.Message);
            Check.Equal((byte)0xB4, create[1]);
            Check.Equal(target.ObjectId, (int)BinaryPrimitives.ReadUInt16LittleEndian(create.AsSpan(2)));
            Check.Equal(target.TemplateId, (int)BinaryPrimitives.ReadUInt16LittleEndian(create.AsSpan(4)));
            Check.Equal(target.NavId, BinaryPrimitives.ReadUInt64LittleEndian(create.AsSpan(25)));
            Check.Equal(target.Position.X, BinaryPrimitives.ReadSingleLittleEndian(create.AsSpan(13)));
            Check.Equal(target.Level, (int)create[9]);
            Check.True(target.Observers.Contains(client.AutoId));
        }
        var players = clients.Select(c => c.Player).ToArray();
        Check.True(!combat.TickWorldCombat(players, 9.1).Any(d => NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0xB4));
        clients[1].Player.Position = new(target.Position.X + 100, target.Position.Y, target.Position.Z);
        var leave = combat.TickWorldCombat(players, 9.2);
        Check.True(leave.Any(d => d.Target == clients[1].Player && NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0x80 &&
            BinaryPrimitives.ReadUInt16LittleEndian(NativeAppCodecs.EncodeServerMessage(d.Message).AsSpan(2)) == target.ObjectId));
        Check.Equal(1, target.Observers.Count);
        clients[1].Player.Position = target.Position;
        combat.TickWorldCombat(players, 9.3);
        Check.Equal(2, target.Observers.Count);
        world.Defeat(target, 10);
        Check.True(!target.Alive);
        var removed = combat.TickWorldCombat(players, 10 + target.RespawnSeconds - .01);
        Check.Equal(2, removed.Count(d => NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0x80 &&
            BinaryPrimitives.ReadUInt16LittleEndian(NativeAppCodecs.EncodeServerMessage(d.Message).AsSpan(2)) == target.ObjectId));
        Check.True(!world.Npcs.Any(n => n.Line == 1 && n.Spawn!.Source == target.Spawn!.Source && n.Alive));
        var created = combat.TickWorldCombat(players, 10 + target.RespawnSeconds);
        var spawned = world.Npcs.Single(n => n.Line == 1 && n.Spawn!.Source == target.Spawn!.Source && n.Alive);
        Check.Equal(target.Actor.Generation + 1, spawned.Actor.Generation);
        Check.True(spawned.ObjectId != target.ObjectId);
        Check.Equal(2, created.Count(d => NativeAppCodecs.EncodeServerMessage(d.Message)[1] == 0xB4 &&
            BinaryPrimitives.ReadUInt16LittleEndian(NativeAppCodecs.EncodeServerMessage(d.Message).AsSpan(2)) == spawned.ObjectId));
    }
}
