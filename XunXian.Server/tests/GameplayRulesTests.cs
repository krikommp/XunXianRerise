using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Resources.Tables;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class GameplayRulesTests
{
    private static OnlinePlayer Enter(OnlineGame game, OfflineControlPlane saves, string name, ulong id, float x, int skill)
    {
        GatewayCharacters.Seed(saves, name, id, x, 10);
        GatewayCharacters.Learn(saves, id, skill);
        var player = new OnlinePlayer { CharacterId = id, AccountId = OfflineCharacters.AccountId(name), UsesNativeWorldFeatures = false };
        Check.True(game.Enter(player, saves.ReadSave(id.ToString())!, 60) != null);
        return player;
    }

    [Test]
    static void quest_requires_kill_and_pays_once_with_party_xp_and_one_loot_claim()
    {
        double time = 100;
        var saves = new OfflineControlPlane();
        var game = new OnlineGame(saves, now: () => time, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();
        game.Combat.ConfigureSkills(new GatewaySkillFixture());
        game.Quests.Rules = new([new(71, KillTemplate: 25124, KillCount: 1, Money: 20, Experience: 25, Skills: [4028])]);
        game.Parties.ConfigureExperience([new(25124, 100, 6, 2, 10, [new([3], 20)])]);
        var a = Enter(game, saves, "a", 141, 10, 4001);
        var b = Enter(game, saves, "b", 142, 10, 4001);
        game.Parties.SetParty(a.CharacterId, [b.CharacterId], PartyLootMode.Roll);
        Check.True(game.AcceptQuest(a, 71).Count == 2);
        Check.Equal(0, game.AcceptQuest(a, 71).Count);
        Check.Equal(0, game.CompleteQuest(a, 71).Count);
        var npc = game.Combat.World.Npcs.Single();
        game.Cast(a, new(4001, (ushort)npc.ObjectId), 60);
        var kill = game.Step(time, 60);
        Check.True(kill.Any(d => d.Target == b && d.Message is CharacterDeath));
        Check.Equal(65, PlayerAttributes.Read(saves.ReadSave("141")!)[PlayerAttributeIds.Experience]);
        Check.Equal(65, PlayerAttributes.Read(saves.ReadSave("142")!)[PlayerAttributeIds.Experience]);
        Check.Equal(0, game.OpenLoot(b, (ushort)npc.ObjectId).Count);
        Check.Equal(0, game.RollPartyLoot(a, (ushort)npc.ObjectId).Count);
        Check.Equal(0, game.RollPartyLoot(a, (ushort)npc.ObjectId).Count);
        var allocation = game.RollPartyLoot(b, (ushort)npc.ObjectId);
        Check.True(allocation.Single().Target == a);
        Check.Equal(0, game.OpenLoot(b, (ushort)npc.ObjectId).Count);
        Check.True(game.OpenLoot(a, (ushort)npc.ObjectId).Count > 0);
        Check.True(game.TakeLoot(a).Count > 0);
        Check.Equal(0, game.TakeLoot(a).Count);
        Check.True(game.CompleteQuest(a, 71).Any(d => d.Message is QuestStatus { Status: 1 }));
        Check.Equal(0, game.CompleteQuest(a, 71).Count);
        var save = saves.ReadSave("141")!;
        Check.Equal(30, PlayerAttributes.Read(save)[PlayerAttributeIds.Money]);
        Check.Equal(90, PlayerAttributes.Read(save)[PlayerAttributeIds.Experience]);
        Check.Equal(1, SavedSkills.ReadPlayerSkills(save)[4028]);
    }

    [Test]
    static void configured_npc_pursues_and_returns_and_summons_snapshot_and_replace()
    {
        double time = 100;
        var saves = new OfflineControlPlane();
        var table = TableManager.Load(_ => new ResourceBlob("index_list.txt", "fixture", "", "header\n"u8.ToArray()), []);
        var game = new OnlineGame(saves, field: new FieldCombatEngine(table), now: () => time, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();
        game.Combat.ConfigureSkills(new GatewaySkillFixture());
        game.Combat.ConfigureNpcMotion([new(25124, 5, 10, 12)]);
        game.Combat.ConfigureSummons([new(4028, 25125, 1, "召唤物", 1, 5, 50, 100, 5, 2, 1, 1, 5)]);
        var a = Enter(game, saves, "a", 151, 3, 4028);
        var npc = game.Combat.World.Npcs.Single();
        var start = npc.Position;
        game.Cast(a, new(4028, 0), 60);
        game.Step(time, 60);
        Check.True(npc.Position.X < start.X);
        var first = game.Combat.World.Npcs.Single(n => n.Summoner == a);
        Check.Equal(500, first.Actor.MaxHealth);
        a.MaxHealth = 1200;
        Check.Equal(500, first.Actor.MaxHealth);
        time += .1;
        game.Cast(a, new(4028, 0), 60);
        game.Step(time, 60);
        var second = game.Combat.World.Npcs.Single(n => n.Summoner == a);
        Check.True(first.CorpseRemoved && second.ObjectId != first.ObjectId);
        Check.Equal(600, second.Actor.MaxHealth);
        a.MoveTo(new(30, 0, 10), a.AreaId);
        npc.Actor.Health = 1;
        for (int i = 0; i < 10; i++) game.Step(time += .041, 60);
        Check.Equal(start, npc.Position);
        Check.Equal(npc.Actor.MaxHealth, npc.Actor.Health);
        game.Leave(a);
        Check.True(!game.Combat.World.Npcs.Any(n => n.Summoner == a));
    }

    internal static void VerifyResourcePack(string original, string sceneRoot, string destination, ushort scene)
    {
        var manifest = WorldPack.Export(original, sceneRoot, scene, destination);
        Check.Equal(scene, WorldPack.Verify(destination).Scene);
        Check.True(manifest.Members.Any(member => member.Source == "pack" && member.Path.Contains("area_refresh")));
        var source = ResourceCatalog.Read(original);
        var converted = ResourceCatalog.Read(Path.Combine(destination, "mb"));
        WorldMaps Maps(ResourceCatalog catalog, string root) => new(catalog,
            catalog.OpenTableManager(GatewayApplication.OnlineTableIds), root, () => 1, _ => 0);
        var old = Maps(source, sceneRoot);
        var next = Maps(converted, Path.Combine(destination, "scn"));
        (int, ulong, float, double, double)[] Spawns(WorldMaps maps) => maps.Populate(maps.Load(scene), new SceneRefreshObjects())
            .Select(npc => (npc.Definition.Template, npc.Placement.NavigationId, (float)npc.Placement.Height,
                npc.Placement.Point.X, npc.Placement.Point.Z)).ToArray();
        var expected = Spawns(old);
        Check.True(expected.Length > 0 && expected.SequenceEqual(Spawns(next)));
        foreach (int template in expected.Select(spawn => spawn.Item1).Distinct().Take(5))
            Check.True(old.Roll(template).SequenceEqual(next.Roll(template)));
        using var app = new GatewayApplication(GatewayRunner.ParseOptions(["--world-pack", destination]));
        Check.True(app.Server.Handlers.Combat.World.Npcs.Count > 0);
    }
}
