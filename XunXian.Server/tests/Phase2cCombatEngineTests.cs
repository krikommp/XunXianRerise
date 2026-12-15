using System.Text;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;

namespace Server;

static class Phase2cCombatEngineTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void skill_catalog_resolves_definitions_contact_and_area_actions()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2c-cat-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "h\n" +
                "grp\t195\tgrp\t0\t1\t0\t0*0*4\n" +
                "mth\t196\tmth\t0\t1\t0\t0*0*4\n" +
                "evt\t197\tevt\t0\t1\t0\t0*0*0\n"));

            var grpCols = new string[24];
            Array.Fill(grpCols, "0");
            grpCols[0] = "2001"; grpCols[2] = "10"; grpCols[20] = "5"; grpCols[21] = "10";
            File.WriteAllBytes(Path.Combine(mb.FullName, "grp.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", grpCols) + "\n"));

            var mthCols = new string[15];
            Array.Fill(mthCols, "0");
            mthCols[0] = "10"; mthCols[2] = "100"; mthCols[6] = "25"; mthCols[11] = "3";
            File.WriteAllBytes(Path.Combine(mb.FullName, "mth.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", mthCols) + "\n"));

            var evtCols = new string[12];
            Array.Fill(evtCols, "0");
            evtCols[0] = "100"; evtCols[1] = "0"; evtCols[2] = "10001"; evtCols[3] = "10";
            evtCols[4] = "1"; evtCols[5] = "4"; evtCols[6] = "0"; evtCols[7] = "90"; evtCols[8] = "6";
            File.WriteAllBytes(Path.Combine(mb.FullName, "evt.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", evtCols) + "\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");
            var catalog = new SkillCatalog(main.Manager);

            var def = catalog[195, 2001];
            Check.Equal(5, def.CooldownSeconds);
            Check.Equal(10f, def.RangeYards);

            var contact = catalog.Contact(195, 2001, metresPerYard: 1.0f);
            Check.Equal(10f, contact.RangeMetres);
            Check.Equal(10, contact.Timing.ReleaseFrames[0]);

            var area = catalog.Area(195, 2001, metresPerYard: 1.0f);
            Check.Equal(1, area.Events.Count);
            Check.Equal(4f, area.Events[0].RadiusMetres);
            Check.Equal(90, area.Events[0].HalfAngleDeg);
            Check.Equal(3f, SkillCatalog.ScopeVerticalLimit(evtCols, 1.0f));
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void field_combat_math_and_trial_combat_engine()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2c-eng-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "h\ndrop\t118\tdrop\t0\t1\t0\t0\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "drop.txt"), Gb18030.GetBytes(
                "h\n500\t9001\t5000\t9002\t1000\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var engine = new TrialCombatEngine(main.Manager);
            engine.Effects.EffectsByGroup[301] = new CombatEffectSpec(
                301, 1, 0, 10,
                new Dictionary<(int, int), int> { [(0, 15)] = 20, [(1, 15)] = 1000, [(1, 31)] = 5000 },
                new HashSet<int>());

            Check.Equal(132, FieldCombatMath.NpcSpellPower(100, engine.Effects, [301]));
            var (nextMana, drained) = FieldCombatMath.DrainMana(50, 30, isPercent: false, maxMana: 100);
            Check.Equal(20, nextMana);
            Check.Equal(30, drained);

            var shield = new ShieldBalance(40);
            var (nextHp, absorbed, overflow) = FieldCombatMath.PeriodicLoss(100, 70, shield);
            Check.Equal(70, nextHp);
            Check.Equal(40, absorbed);
            Check.Equal(30, overflow);

            var drops = FieldCombatMath.RollDropTable(main.Manager, 500, _ => 2000);
            Check.Equal(1, drops.Count);
            Check.Equal(9001, drops[0].TemplateId);

            engine.Skills[2001] = new TrialSkill(2001, 5, 10f, 100, 20, 0, 0.2, 0.4, 0.6, 1.0);
            Check.Equal(30, engine.ResolveSkillCost(2001, 1, [301]));

            engine.ScheduleImpact(new TrialImpact(10.5, 2, 2001, 1));
            engine.ScheduleImpact(new TrialImpact(10.2, 1, 2001, 1));
            var drainedImpacts = engine.DrainImpactsThrough(10.3);
            Check.Equal(1, drainedImpacts.Count);
            Check.Equal(1, drainedImpacts[0].Target);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
