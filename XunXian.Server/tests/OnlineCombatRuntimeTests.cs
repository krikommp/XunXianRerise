using System.Text;
using XunXian.Core;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Protocol;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class OnlineCombatRuntimeTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    sealed class TestSkillRules(Func<int, bool, CastProgram> compile, int playerDamage = 7, int npcDamage = 9) : IOnlineSkillRules
    {
        public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool down, Func<int, int> draw, bool npc = false) =>
            compile(id, npc);
        public float ActorRadius(int template) => 0f;
        public float GroundSpeed(int template, int column) => 1f;
        public bool HasWeapons(byte[] save, int flags) => true;
        public int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target) => npcDamage;
        public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target, IEnumerable<ushort> groups) => playerDamage;
        public RecoveryRules Recovery => throw new NotSupportedException();
    }

    static OnlinePlayer EnterPlayer(OnlineGame game, OfflineControlPlane saves, string account, ulong id, Vec3F position, ushort? skillId = null)
    {
        GatewayCharacters.Seed(saves, account, id, 6, 10);
        if (skillId.HasValue) GatewayCharacters.Learn(saves, id, skillId.Value);
        var player = new OnlinePlayer
        {
            CharacterId = id,
            AccountId = OfflineCharacters.AccountId(account),
            UsesNativeWorldFeatures = false,
        };
        Check.True(game.Enter(player, saves.ReadSave(id.ToString())!, 60) != null);
        player.Position = position;
        return player;
    }

    [Test]
    static void player_projectile_lands_after_caster_moves_out_of_range_and_arc()
    {
        double now = 100.0;
        using var saves = new OfflineControlPlane();
        using var game = new OnlineGame(saves, now: () => now, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();
        // Narrow 10-degree arc, reach 10, travel 1m/step (so 10m = 10 steps = 0.40s flight).
        game.Combat.ConfigureSkills(new TestSkillRules((id, npc) =>
            new CastProgram(0, 0, 0, 10f, false, 0, [new CastContact(0.0, 10f, 0, 0, TravelPerStep: 1f, Arc: 10)])));

        // NPC spawns at (10, _, 10). Place caster at (18, 50, 10) -> distance 8 <= 10.
        var caster = EnterPlayer(game, saves, "proj_p1", 601, new Vec3F(18f, 50f, 10f), skillId: 4001);
        game.Step(now, 60);
        var npc = game.Combat.World.Npcs.Single();
        int initialHp = npc.Actor.Health;

        var start = game.Cast(caster, new CastIntent(4001, (ushort)npc.ObjectId), 60);
        Check.True(start.Any(d => d.Message is SkillStart));

        // Step next frame to fire the projectile (flight = 8 steps = 0.32s, due = 100.36).
        now += 0.04;
        game.Step(now, 60);
        Check.Equal(initialHp, npc.Actor.Health);

        // Move caster far behind the NPC and out of reach (10 -> -30 is 40m away, opposite direction) and turn away.
        caster.Position = new Vec3F(-30f, 50f, 10f);
        caster.Yaw = (ushort)((caster.Yaw + 180) % 360);

        // Advance past arrival: projectile must still hit because target is still present.
        now += 0.40;
        game.Step(now, 60);
        Check.Equal(initialHp - 7, npc.Actor.Health);
    }

    [Test]
    static void npc_projectile_lands_after_target_moves_out_of_range_and_arc()
    {
        var dir = Directory.CreateTempSubdirectory("xx-npc-proj-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");
            var field = new FieldCombatEngine(main.Manager);

            double now = 100.0;
            using var saves = new OfflineControlPlane();
            using var game = new OnlineGame(saves, field: field, now: () => now, draw: _ => 0);
            game.Combat.World.Maps = new FieldMapFixture();
            // NPC skill 6010 fires a narrow-arc projectile with reach 10 and travel 1m/step.
            game.Combat.ConfigureSkills(new TestSkillRules((id, npc) =>
                new CastProgram(0, 0, 0, 10f, false, 0, [new CastContact(0.0, 10f, 0, 0, TravelPerStep: 1f, Arc: 10)])));

            var target = EnterPlayer(game, saves, "npcproj_p1", 602, new Vec3F(18f, 50f, 10f));
            game.Step(now, 60);
            var npc = game.Combat.World.Npcs.Single();
            int initialHp = target.CombatHealth;

            // Give NPC threat so StepAi picks skill 6010 on the next frame.
            npc.Actor.ThreatTargets[target.AutoId] = 100;
            now += 0.04;
            var castDeliveries = game.Step(now, 60);
            Check.True(castDeliveries.Any(d => d.Message is SkillStart));

            // Next tick launches the projectile (due at ~100.40).
            now += 0.04;
            game.Step(now, 60);
            Check.Equal(initialHp, target.CombatHealth);

            // Move target out of range and behind the NPC.
            target.Position = new Vec3F(-30f, 50f, 10f);

            // Advance past projectile arrival; NPC projectile should still land.
            now += 0.40;
            game.Step(now, 60);
            Check.Equal(initialHp - 9, target.CombatHealth);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void player_state_cancel_and_expiry_broadcast_to_viewers()
    {
        double now = 100.0;
        using var saves = new OfflineControlPlane();
        using var game = new OnlineGame(saves, now: () => now, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();

        var owner = EnterPlayer(game, saves, "buff_owner", 603, new Vec3F(10f, 50f, 10f));
        var near = EnterPlayer(game, saves, "buff_near", 604, new Vec3F(20f, 50f, 10f));
        var far = EnterPlayer(game, saves, "buff_far", 605, new Vec3F(200f, 50f, 10f));

        owner.ActiveStates[1] = (Group: 1001, ExpiresAt: 200.0);
        owner.ActiveStates[2] = (Group: 1002, ExpiresAt: 105.0);

        // Cancel state 1 -> both owner and near viewer receive SwordState remove; far viewer does not.
        var cancelled = game.CancelState(owner, 1, sight: 60);
        var cancelTargets = cancelled
            .Where(d => d.Message is SwordState { Remove: true, Serial: 1, Group: 1001 } s && s.ObjectAutoId == (ushort)owner.AutoId)
            .Select(d => d.Target)
            .ToHashSet();
        Check.True(cancelTargets.Contains(owner));
        Check.True(cancelTargets.Contains(near));
        Check.True(!cancelTargets.Contains(far));
        Check.True(!owner.ActiveStates.ContainsKey(1));

        // Expire state 2 -> both owner and near viewer receive SwordState remove; far viewer does not.
        now = 105.0;
        var expired = game.Step(now, 60);
        var expireTargets = expired
            .Where(d => d.Message is SwordState { Remove: true, Serial: 2, Group: 1002 } s && s.ObjectAutoId == (ushort)owner.AutoId)
            .Select(d => d.Target)
            .ToHashSet();
        Check.True(expireTargets.Contains(owner));
        Check.True(expireTargets.Contains(near));
        Check.True(!expireTargets.Contains(far));
        Check.True(!owner.ActiveStates.ContainsKey(2));
    }

    [Test]
    static void npc_expired_effects_are_removed_and_broadcast_to_viewers()
    {
        double now = 100.0;
        using var saves = new OfflineControlPlane();
        using var game = new OnlineGame(saves, now: () => now, draw: _ => 0);
        game.Combat.World.Maps = new FieldMapFixture();

        var near = EnterPlayer(game, saves, "npc_eff_near", 606, new Vec3F(15f, 50f, 10f));
        var far = EnterPlayer(game, saves, "npc_eff_far", 607, new Vec3F(200f, 50f, 10f));
        game.Step(now, 60);
        var npc = game.Combat.World.Npcs.Single();
        Check.True(near.VisibleNpcs.Contains(npc.ObjectId));
        Check.True(!far.VisibleNpcs.Contains(npc.ObjectId));

        // ApplyNpcEffect stores (group, deadline) keyed by serial.
        npc.Actor.Effects[1] = (2001, 105.0);
        npc.Actor.Effects[2] = (2002, 200.0);

        now = 104.0;
        var before = game.Step(now, 60);
        Check.True(npc.Actor.Effects.ContainsKey(1));
        Check.True(!before.Any(d => d.Message is SwordState { Remove: true }));

        now = 105.0;
        var after = game.Step(now, 60);
        Check.True(!npc.Actor.Effects.ContainsKey(1));
        Check.True(npc.Actor.Effects.ContainsKey(2));
        var removeDeliveries = after
            .Where(d => d.Message is SwordState { Remove: true, Serial: 1, Group: 2001 } s && s.ObjectAutoId == (ushort)npc.ObjectId)
            .Select(d => d.Target)
            .ToHashSet();
        Check.True(removeDeliveries.Contains(near));
        Check.True(!removeDeliveries.Contains(far));
    }
}
