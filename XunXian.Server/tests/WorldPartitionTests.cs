using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class WorldPartitionTests
{
    [Test]
    static void duplicate_account_is_rejected_until_leave()
    {
        using var storage = new OfflineControlPlane();
        using var game = new OnlineGame(storage);
        var first = Seed(storage, "same-account", 1);
        var second = Seed(storage, "same-account", 2);
        Check.True(game.Enter(first, storage.ReadSave("1")!, 60) != null);
        Check.True(game.Enter(second, storage.ReadSave("2")!, 60) == null);
        Check.Equal(first, game.PlayersInScene(1, 1).Single());
        game.Leave(first);
        Check.Equal(0, game.PlayersInScene(1, 1).Count);
        Check.True(game.Enter(second, storage.ReadSave("2")!, 60) != null);
    }

    [Test]
    static void transfer_changes_scene_and_line_without_cross_instance_sight_or_appearance()
    {
        using var storage = new OfflineControlPlane();
        using var game = new OnlineGame(storage, tables: (_, _) => null)
        {
            Lines = new([new(1, new(1, 1), "First"), new(2, new(1, 2), "Second")], 1,
                [new(1, 1, 1, new(0, 0, 0), 5, 2, 2, new(0, 0, 0))])
        };
        OnlinePlayer Enter(string name, ulong id, int scene, byte line)
        {
            var player = Seed(storage, name, id);
            player.SceneId = scene;
            player.GzsIndex = line;
            var save = player.LocatedSave(storage.ReadSave(id.ToString())!);
            storage.WriteSave(id.ToString(), save);
            Check.True(game.Enter(player, save, 60) != null);
            return player;
        }
        var traveller = Enter("traveller", 1, 1, 1);
        var sourcePeer = Enter("source", 2, 1, 1);
        var destinationPeer = Enter("destination", 3, 2, 2);
        var sameScene = Enter("same-scene", 4, 2, 1);
        var sameLine = Enter("same-line", 5, 1, 2);
        var otherViewer = Enter("other-viewer", 6, 2, 1);
        Check.Equal(traveller.AutoId, sameScene.AutoId);
        Check.True(ReferenceEquals(game.World, game.Combat.World));
        game.Step(1, 60);

        var deliveries = game.Travel(traveller, 1, 60);
        Check.True(deliveries.Any(delivery => delivery.Target == sourcePeer && delivery.Message is CharacterOutOfSight));
        Check.True(deliveries.Any(delivery => delivery.Target == destinationPeer && delivery.Message is PlayerCreate));
        Check.True(deliveries.All(delivery => delivery.Target == traveller || delivery.Target == sourcePeer || delivery.Target == destinationPeer));
        Check.Equal(sourcePeer, game.PlayersInScene(1, 1).Single());
        Check.True(game.PlayersInScene(2, 2).ToHashSet().SetEquals([traveller, destinationPeer]));
        Check.True(game.Sight.Sees(otherViewer.CharacterId, sameScene.AutoId));

        var appearance = game.ToggleAvatar(traveller, 42, 60).Where(delivery => delivery.Message is EquipmentAppearanceChanged);
        Check.True(appearance.Select(delivery => delivery.Target).ToHashSet().SetEquals([traveller, destinationPeer]));
        Check.Equal(sameLine, game.PlayersInScene(1, 2).Single());
    }

    [Test]
    static void overlapping_npc_ids_keep_sight_and_release_local_to_the_instance()
    {
        var world = new OnlineWorld { Maps = new FieldMapFixture() };
        world.Enter(1, 1);
        world.Enter(1, 2);
        var firstNpc = world.NpcsInScene(1, 1).Single();
        var secondNpc = world.NpcsInScene(1, 2).Single();
        Check.Equal(firstNpc.ObjectId, secondNpc.ObjectId);
        var first = new OnlinePlayer { SceneId = 1, GzsIndex = 1, AutoId = world.Allocate(1, 1), Position = firstNpc.Position };
        var second = new OnlinePlayer { SceneId = 1, GzsIndex = 2, AutoId = world.Allocate(1, 2), Position = secondNpc.Position };
        Check.Equal(first.AutoId, second.AutoId);
        Check.True(first.AutoId != firstNpc.ObjectId);
        Check.Equal(secondNpc, world.FindNpc(1, 2, firstNpc.ObjectId));
        Check.True(world.FindNpc(2, 2, firstNpc.ObjectId) == null);
        Check.Equal(firstNpc, world.SyncSight(first, 60).Entered.Single());
        Check.Equal(secondNpc, world.SyncSight(second, 60).Entered.Single());

        second.OpenLootTargetId = (ushort)secondNpc.ObjectId;
        second.Position = new(200, 0, 200);
        Check.Equal(secondNpc.ObjectId, world.SyncSight(second, 60).Left.Single());
        Check.Equal((ushort)0, second.OpenLootTargetId);
        Check.True(!secondNpc.Observers.Contains(second.AutoId) && firstNpc.Observers.Contains(first.AutoId));

        second.Position = secondNpc.Position;
        world.SyncSight(second, 60);
        firstNpc.Actor.ThreatTargets[first.AutoId] = secondNpc.Actor.ThreatTargets[second.AutoId] = 1;
        world.Leave(second);
        Check.True(!secondNpc.Observers.Contains(second.AutoId) && firstNpc.Observers.Contains(first.AutoId));
        Check.True(!secondNpc.Actor.ThreatTargets.ContainsKey(second.AutoId) && firstNpc.Actor.ThreatTargets.ContainsKey(first.AutoId));
    }

    [Test]
    static void leave_clears_world_and_transient_combat_state()
    {
        using var storage = new OfflineControlPlane();
        using var game = new OnlineGame(storage);
        game.World.Maps = new FieldMapFixture();
        var player = Seed(storage, "combat-reset", 1, 10, 10);
        Check.True(game.Enter(player, storage.ReadSave("1")!, 60) != null);
        var target = new OnlineCombat.Target(null, game.World.Npcs.Single());
        var selection = new OnlineCombat.SkillSelection(new GatewaySkillFixture(), null);
        player.OnlineCast = new(null!, 1, 1, 60, target, 0, selection);
        player.SkillApproach = new(new(1, 1), target, null!, default!, 60, selection.Retain());
        player.SkillProjectiles.Add(new(target, default!, 1, 90, 1, 2, 60, selection.Retain(), player.Generation));
        player.SkillRageStates[1] = new(1, 2, 3, 1, 1);
        player.ActiveStates[1] = (1, 3);
        player.InFight = true;
        player.Yaw = 90;
        player.RecoverySecond = 1;
        var rageClock = player.RageClock;
        Check.True(player.Navigation != null);

        game.Leave(player);
        Check.True(!player.InWorld && player.AutoId == 0 && player.Navigation == null);
        Check.True(!player.InFight && player.Yaw == 0 && player.RecoverySecond == null && player.RageClock != rageClock);
        Check.True(player.OnlineCast == null && player.SkillApproach == null && player.SkillProjectiles.Count == 0);
        Check.True(player.SkillRageStates.Count == 0 && player.ActiveStates.Count == 0 && player.VisibleNpcs.Count == 0);
    }

    private static OnlinePlayer Seed(OfflineControlPlane storage, string account, ulong id, float x = 0, float z = 0)
    {
        GatewayCharacters.Seed(storage, account, id, x, z);
        return new() { AccountId = OfflineCharacters.AccountId(account), CharacterId = id };
    }
}
