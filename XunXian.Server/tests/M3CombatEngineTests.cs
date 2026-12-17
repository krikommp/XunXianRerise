using XunXian.Core;
using System.Text;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;

namespace Server;

static class M3CombatEngineTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void trial_combat_full_cast_seal_shield_and_periodic_lifecycle()
    {
        var dir = Directory.CreateTempSubdirectory("xx-m3-trial-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var engine = new TrialCombatEngine(main.Manager);
            engine.Skills[2004] = new TrialSkill(2004, 5, 10f, 100, 20, 0, 0.2, 0.4, 0.2, 0.8);
            engine.SealChains[2004] = new SealChain(2001, 700, 2004, BonusPercent: 50);

            int mp = 50;
            var cast = engine.StartCast(targetId: 99, skillId: 2004, now: 10.0, generation: 1, consumeSeal: true);
            Check.True(engine.StepCast(cast, rank: 1, ref mp, [], now: 10.2, out var impact1));
            Check.True(cast.Paid);
            Check.Equal(30, mp);
            Check.True(impact1 == null);

            Check.True(engine.StepCast(cast, rank: 1, ref mp, [], now: 10.4, out var impact2));
            Check.True(impact2 != null);

            var due = engine.DrainImpactsThrough(10.4);
            Check.Equal(1, due.Count);

            int targetHp = 500;
            var shield = new ShieldBalance(50);
            var resHit = engine.ResolveImpact(
                due[0],
                casterPower: 100,
                casterLevel: 10,
                targetDefense: 50,
                targetLevel: 10,
                ref targetHp,
                new Dictionary<int, (int, double)>(),
                new Dictionary<int, (int, double)>(),
                shield);

            Check.True(!resHit.Rejected);
            Check.Equal(50, resHit.AbsorbedByShield);
            Check.True(resHit.ShieldBroken);
            Check.True(targetHp < 500);

            engine.SchedulePeriodicDamage(99, 2004, new DamageCycle(2, 2, 25), startAt: 10.0);
            Check.Equal(0, engine.TickPeriodicDamage(11.0, _ => 500).Count);
            var dots = engine.TickPeriodicDamage(12.0, _ => 500);
            Check.Equal(1, dots.Count);
            Check.Equal(25, dots[0].Damage);

            engine.Soldiers[1] = new SummonedSoldier { Actor = 1, Expires = 15.0 };
            engine.StepSoldiers(16.0);
            Check.Equal(0, engine.Soldiers.Count);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void field_combat_ai_threat_taunt_phase_death_and_respawn()
    {
        var dir = Directory.CreateTempSubdirectory("xx-m3-field-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\ndrop\t118\tdrop\t0\t1\t0\t0\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "drop.txt"), Gb18030.GetBytes("h\n500\t9001\t10000\n"));
            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var engine = new FieldCombatEngine(main.Manager);
            var profile = new SentryProfile(
                TemplateId: 6110,
                Level: 10,
                MaxHealth: 1000,
                BaseAttack: 50,
                AggroRangeMetres: 15f,
                Bands: [new AttackBand(0f, 5f, [3001])],
                Rules: [],
                CooldownsSeconds: new Dictionary<int, int> { [3001] = 2 },
                LeashRangeMetres: 30f,
                SelfHeal: new SelfHeal([new HealSlot(3002, 100, 10, 0.3f)]),
                Transitions: [new FightTransition(1, 1.0f, TargetPhase: 2)]);

            var sentry = new SentryActor(10, profile, new Vec3F(0, 0, 0));
            Check.Equal("idle", engine.StepAi(sentry, _ => new Vec3F(2, 0, 0), 10.0, _ => 0).State);

            FieldCombatEngine.OnDamaged(sentry, attackerId: 1, damage: 100, threatDelta: 100, percentageThreat: false);
            FieldCombatEngine.OnDamaged(sentry, attackerId: 2, damage: 450, threatDelta: 500, percentageThreat: false);
            engine.ApplyTaunt(sentry, attackerId: 1, expiresAt: 15.0);

            var step1 = engine.StepAi(sentry, _ => new Vec3F(3, 0, 0), now: 10.0, _ => 0);
            Check.Equal("cast", step1.State);
            Check.Equal(1, step1.SelectedTargetId!.Value); // taunt locked to 1
            Check.Equal(3001, step1.SelectedSkillId!.Value);
            Check.Equal(2, step1.TransitionedPhase!.Value); // HP 450/1000 <= 50%

            // Drop HP below 30% -> self heal triggers
            FieldCombatEngine.OnDamaged(sentry, attackerId: 2, damage: 250, threatDelta: 10, percentageThreat: false);
            var stepHeal = engine.StepAi(sentry, _ => new Vec3F(3, 0, 0), now: 11.0, _ => 0);
            Check.Equal("self_heal", stepHeal.State);
            Check.Equal(3002, stepHeal.SelectedSkillId!.Value);

            var death = engine.OnDeath(sentry, now: 12.0, respawnSeconds: 10.0, _ => 0, dropTableId: 500);
            Check.Equal(1, death.FirstAttackerId!.Value);
            Check.Equal(1, death.Drops.Count);
            Check.Equal(9001, death.Drops[0].TemplateId);

            Check.True(!engine.TryRespawn(sentry, 20.0));
            Check.True(engine.TryRespawn(sentry, 22.0));
            Check.Equal(1000, sentry.Health);
            Check.Equal(2, sentry.Generation);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void real_dpk_verifies_npc_fight_and_drop_tables()
    {
        var root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var manager = ResourceCatalog.Read(root).OpenTableManager([
            KnownTableIds.NpcTemplate,
            KnownTableIds.NpcFight,
            KnownTableIds.Drop,
        ]);

        var npcTable = manager.Table(KnownTableIds.NpcTemplate);
        var fightTable = manager.Table(KnownTableIds.NpcFight);
        int npcKey = npcTable.ByKey.Keys.OrderBy(k => k).First(k => fightTable.ByKey.ContainsKey(NpcTemplateRow.Read(manager, k).FightId));
        var npc = NpcTemplateRow.Read(manager, npcKey);
        var fight = NpcFightRow.Read(manager, npc.FightId);
        Check.True(fight.Level >= 0);

        var dropTable = manager.Table(KnownTableIds.Drop);
        int dropKey = dropTable.ByKey.Keys.OrderBy(k => k).First();
        var rolled = FieldCombatMath.RollDropTable(manager, dropKey, _ => 0);
        Check.True(rolled.Count >= 0);
    }
}
