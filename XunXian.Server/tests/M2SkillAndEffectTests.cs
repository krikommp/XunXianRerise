using XunXian.Core;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace Server;

static class M2SkillAndEffectTests
{
    [Test]
    static void skill_runtime_scope_arc_combo_motion_and_hit_math()
    {
        var origin = new Vec3F(0f, 0f, 0f);
        Check.True(SkillMotionMath.InArc(origin, new Vec3F(10f, 0f, 0f), yaw: 270, halfAngle: 15));
        Check.True(!SkillMotionMath.InArc(origin, new Vec3F(-10f, 0f, 0f), yaw: 270, halfAngle: 15));

        Check.True(SkillMotionMath.InScope3D(origin, new Vec3F(0f, 1f, -3f), yawDeg: 0, pitchDeg: 0,
            radius: 5f, halfAngle: 45, halfHeight: 2f));
        Check.True(!SkillMotionMath.InScope3D(origin, new Vec3F(0f, 5f, -3f), yawDeg: 0, pitchDeg: 0,
            radius: 5f, halfAngle: 45, halfHeight: 2f));

        var combo = SkillMotionMath.SelectComboSlots(1, [20, 30, 50], _ => 25);
        Check.Equal(1, combo.Length);
        Check.Equal(1, combo[0]);

        var motion = NpcGroundMotion.Start(origin, new Vec3F(10f, 0f, 0f), speed: 1f, now: 0.0, actor: 1);
        var pos = motion.Advance(now: 0.40, actor: 1);
        Check.True(pos.HasValue);
        Check.True(pos!.Value.X > 0f);

        var shift = new TargetShift("area", Yards: 2);
        var end = shift.Endpoint(origin, new Vec3F(10f, 0f, 0f), yaw: 0, metresPerYard: 1f);
        Check.Equal(2f, end.X);

        var hit = new SkillHit(Level: 10, Luck: 0, Physical: new DamagePart(100, 20, 100, Defense: 100, LevelFactor: 10, CriticalChance: 0));
        Check.True(hit.ResolveTotal() > 0);
        Check.Equal(1, SkillMotionMath.TriggerFrames(0, 5, 10).Length);
        Check.Equal(3, SkillMotionMath.TriggerFrames(1, 5, 10).Length);
        Check.True(SkillMotionMath.MethodRandom(42) != 42);
    }

    [Test]
    static void skill_catalog_interval_switches_and_enabled_frames()
    {
        var events = new[]
        {
            new[] { "10", "1", "10001", "5", "0", "4", "0", "180" },
            new[] { "11", "0", "10005", "5", "10", "1", "0", "0" },
        };
        var switches = SkillCatalog.IntervalSwitches(events, lifetime: 15, kind: "10001");
        var enabled = SkillCatalog.EnabledFrames(events[0], lifetime: 15, switches).ToArray();
        // Lifetime 15 step 5 => [0, 5, 10, 15]; disabled at frame >= 5 => only [0]
        Check.Equal(1, enabled.Length);
        Check.Equal(0, enabled[0]);
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void real_dpk_verifies_method_units_traits_and_combat_effects()
    {
        var root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var manager = ResourceCatalog.Read(root).OpenTableManager([
            KnownTableIds.GlobalSetting,
            196, 197, 198,
            KnownTableIds.StateTrait,
            KnownTableIds.StateData,
            KnownTableIds.StateGroup,
            KnownTableIds.StateBinding,
            199, 200, 226, 227,
        ]);

        var ctx = new CombatEffectContext(manager);
        var stateTable = manager.Table(KnownTableIds.StateGroup);
        int anyGroupWithTrait = stateTable.ByKey.Keys.OrderBy(k => k).First(k =>
        {
            var children = StateGroupRow.Read(manager, k).ChildIds;
            return children.Length > 0 && children[0] > 0
                && manager.Table(KnownTableIds.StateData).ByKey.ContainsKey(children[0])
                && StateDataRow.Read(manager, children[0]).TraitId > 0
                && manager.Table(KnownTableIds.StateTrait).ByKey.ContainsKey(StateDataRow.Read(manager, children[0]).TraitId);
        });

        var active = new Dictionary<int, (int Serial, double Deadline)>
        {
            [anyGroupWithTrait] = (1, 100.0),
        };
        var channels = CombatEffectMath.DamageChannels(ctx, active, now: 10.0);
        // Should resolve without throwing against real DPK tables 205 -> 204 -> 203
        Check.True(channels == null || channels.HasValue);

        var unitBank = manager.Table(199);
        int firstUnit = unitBank.ByKey.Keys.OrderBy(k => k).First();
        var resolvedUnit = MethodUnitRow.Resolve(manager, firstUnit);
        Check.Equal(200, resolvedUnit.TriggerBankTableId);

        var catalog = new SkillCatalog(manager);
        int skillWithStates = manager.Table(196).ByKey.Keys.OrderBy(k => k).First(k =>
        {
            var mIds = SkillGroupRow.Read(manager, 196, k).MethodIds;
            return mIds.Length > 0 && manager.Table(197).ByKey.ContainsKey(mIds[0])
                && TableReader.ParseIntArray(manager.Table(197).Row(mIds[0]).Cells[2]).All(e => manager.Table(198).ByKey.ContainsKey(e));
        });
        var def = catalog[196, skillWithStates];
        _ = SkillCatalog.HitStateSlots(def.Methods[0]);
    }

    [Test]
    static void npc_ground_motion_advances_on_negative_actor_phase()
    {
        var origin = new Vec3F(0f, 0f, 0f);
        var target = new Vec3F(100f, 0f, 0f);
        // Python: (tick + (-actor)) // 5. For actor=1: tick=0 -> -1, tick=1 -> 0, tick=4 -> 0, tick=6 -> 1.
        var npc = NpcGroundMotion.Start(origin, target, speed: 1f, now: 0.0, actor: 1);
        Check.Equal(-1L, npc.LastUpdate);
        Check.Equal(5f, npc.Predict(now: 0.04, actor: 1).X);
        var atTick1 = npc.Advance(now: 0.04, actor: 1);
        Check.True(atTick1.HasValue);
        Check.Equal(5f, atTick1!.Value.X);
        Check.True(!npc.Advance(now: 0.16, actor: 1).HasValue);
        Check.Equal(5f, npc.Predict(now: 0.16, actor: 1).X);
        var atTick6 = npc.Advance(now: 0.24, actor: 1);
        Check.True(atTick6.HasValue);
        Check.Equal(10f, atTick6!.Value.X);

        // Player GroundMotion uses (tick + actor) // 5: for actor=1, tick=1 -> 0 (no advance), tick=4 -> 1 (advances).
        var player = new GroundMotion(origin, target, speed: 1f, GroundMotion.UpdateCount(0.0, 1));
        Check.True(!player.Advance(now: 0.04, actor: 1).HasValue);
        var playerTick4 = player.Advance(now: 0.16, actor: 1);
        Check.True(playerTick4.HasValue);
        Check.Equal(5f, playerTick4!.Value.X);
    }
}
