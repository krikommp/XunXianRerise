using System.Globalization;
using XunXian.Gameplay.Skills;

namespace Server;

static class SkillCompilerTests
{
    [Test]
    static void compile_preserves_skill_methods_timing_payloads_and_rank_cache()
    {
        var root = Directory.CreateTempSubdirectory("xx-skill-compiler-");
        var tables = new Dictionary<int, string[]>
        {
            [23] = [Row(3, (1, "0.5"))],
            [196] = [Row(320, (2, "701*803"), (5, "65538"), (6, "72"), (10, "1024"), (20, "12"),
                (21, "6"), (23, "1")), Row(321, (2, "804"))],
            [197] = [Row(701, (2, "4*1*3*2*8*9*10*11*12*13*14*15*16*17*18*19*20*21"), (6, "8"),
                (8, "98306"), (10, "12"), (31, "-20001"), (32, "80"), (39, "-20001")),
                Row(803, (2, "5*6"), (6, "5"), (8, "2147483650"), (10, "6"),
                    (33, "-20001"), (34, "65"), (40, "5")),
                Row(804, (2, "22*23"), (6, "3"), (19, "51"), (20, "100"))],
            [198] = [Event(1, 0, 10001, 8, 0, "6", arg7: "75"), Event(2, 4, 10001, 0, 1, "8", arg7: "60"),
                Event(3, 0, 30001, 0, 0), Event(4, 0, 20013, 3, 0),
                Event(5, 0, 10001, 1, 3, "5"), Event(6, 0, 10001, 2, 4, "4"),
                Event(8, 0, 10006, 8, 0, "41", arg7: "803"), Event(9, 4, 10006, 0, 1, "42", arg7: "803"),
                Event(10, 4, 10006, 0, 2, "43", arg7: "803"), Event(11, 4, 10006, 0, 5, "44", arg7: "803"),
                Event(12, 4, 10006, 0, 7, "45", arg7: "803"), Event(13, 4, 10006, 0, 8, "46", arg7: "803"),
                Event(14, 4, 10006, 0, 13, "47", arg7: "803"), Event(15, 4, 10006, 0, 0, arg7: "999"),
                Event(16, 0, 20018, 5, 41), Event(17, 0, 20018, 5, 42), Event(18, 0, 10002, 5, 42),
                Event(19, 0, 20006, 5, 0, "2", "1"), Event(20, 0, 20010, 5, 1, "9", "1"),
                Event(21, 0, 22222, 5, 0), Event(22, 4, 10001, 0, 3), Event(23, 4, 20014, 0, 20, "3100")],
            [199] = [Row(41, (2, "90"), (4, "24")), Row(42, (2, "91"))],
            [200] = [Event(90, 0, 20017, 1, 2500), Event(91, 0, 30001, 0, 0)],
            [204] = [Row(61, (2, "20"), (10, "2"), (15, "3"))],
            [205] = [Row(51, (3, "61"))],
            [209] = [Row(320, (7, "30"), (8, "20"), (11, "7"), (20, "60"), (21, "40"), (24, "11"))],
        };
        string index = Path.Combine(root.FullName, "index_list.txt");
        string TablePath(int id) => Path.Combine(root.FullName, $"t{id}.txt");
        try
        {
            File.WriteAllLines(index, new[] { "h" }.Concat(tables.Keys.Select(id =>
                $"t{id}\t{id}\tt{id}\t{(id is 23 or 198 or 200 ? 0 : 1)}\t1\t0\t0*3*4")));
            foreach (var (id, rows) in tables)
                File.WriteAllLines(TablePath(id), new[] { "h" }.Concat(rows));

            var catalog = new SkillCatalog(ResourceCatalog.Read(root.FullName).OpenTableManager(tables.Keys));
            var rank1 = new SkillKey(320, 1);
            var rank2 = new SkillKey(320, 2);
            var skill = catalog.Compile(196, 320, 1);
            Check.Equal(rank1, skill.Key);
            Check.Equal(0, skill.EntrySlot);
            Check.Equal(65538u, skill.Flags);
            Check.True(skill.AutoApproach);
            Check.Equal((ushort)12, skill.CooldownGroup);
            Check.Equal(6, skill.CooldownSeconds);
            Check.Equal(1024, skill.WeaponFlags);
            Check.Equal(2, skill.Methods.Length);
            var first = skill.Methods[0];
            var last = skill.Methods[1];
            Check.Equal(98306u, first.Flags);
            Check.Equal(2147483650u, last.Flags);
            Check.Equal(701, first.MethodKey);
            Check.Equal(8, first.Frames);
            Check.Equal(72, first.TargetMask);
            Check.Equal(1, first.TargetMode);
            Check.Equal(6f, first.ReachMetres);
            Check.Equal<int?>(1, first.FallthroughSlot);
            Check.Equal<int?>(null, last.FallthroughSlot);
            Check.Equal<SkillEventTime?>(new SkillEventTime(SkillEventAnchor.MethodStart, 3), first.PaymentTime);
            Check.Equal<SkillEventTime?>(new SkillEventTime(SkillEventAnchor.MethodEnd, 0), last.PaymentTime);
            Check.Equal(new SkillCost(SkillResource.Mana, 7), first.Costs.Single());
            Check.Equal(new SkillCost(SkillResource.Rage, 5), last.Costs.Single());
            Check.True(first.Jumps.Select(jump => jump.Mode).SequenceEqual([0, 1, 2, 5, 7, 8, 13]));
            Check.True(first.Jumps.Select(jump => jump.Operand).SequenceEqual([41, 42, 43, 44, 45, 46, 47]));
            Check.True(first.Jumps.All(jump => jump.DestinationSlot == 1));
            Check.True(first.Jumps.Select(jump => jump.Order).SequenceEqual([4, 5, 6, 7, 8, 9, 10]));
            Check.True(first.Events.Select(effect => effect.Order).SequenceEqual([13, 14, 15, 16, 12, 1, 3]));
            var physical = first.Events.OfType<CompiledContact>().ToArray();
            Check.True(physical.Select(hit => hit.Mode).SequenceEqual(new byte[] { 0, 1 }));
            Check.Equal(75, physical[0].ArcDegrees);
            Check.Equal(3f, physical[0].ReachMetres);
            Check.Equal(SkillDamageKind.Physical, physical[0].DamageKind);
            Check.Equal(30u, physical[0].Flat);
            var spell = last.Events.OfType<CompiledContact>().ToArray();
            Check.True(spell.Select(hit => hit.Mode).SequenceEqual(new byte[] { 3, 4 }));
            Check.Equal(SkillDamageKind.Spell, spell[0].DamageKind);
            Check.Equal(20u, spell[0].Flat);
            var units = first.Events.OfType<CompiledSpawnUnit>().OrderBy(unit => unit.Order).ToArray();
            Check.True(units[0] is { UnitId: 41, EventCode: 20018, Flight: { Speed: 0.25f, Lifetime: 24 } });
            Check.Equal(new SkillEventTime(SkillEventAnchor.MethodStart, 6), units[0].Time);
            Check.True(units[1] is { UnitId: 42, EventCode: 20018, Flight: null });
            Check.True(units[2] is { UnitId: 42, EventCode: 10002, Flight: null });
            Check.True(first.Events.OfType<CompiledDispel>().Single() is { Mode: 2, Value: 1 });
            Check.Equal(9, first.Events.OfType<CompiledRage>().Single().Amount);
            Check.True(skill.Diagnostics.Select(entry => entry.EventCode).SequenceEqual([10006, 22222]));
            Check.True(skill.Diagnostics[0].Reason.Contains("999", StringComparison.Ordinal));

            var self = catalog.Compile(196, 321, 1).Methods.Single();
            Check.True(self.Events[0] is CompiledState { Group: 51, DurationSeconds: 20, IntervalSeconds: 2, RagePerPulse: 3 });
            Check.True(self.Events[1] is CompiledSummon { SummonType: 20, TemplateId: 3100 });

            var ranks = catalog.CompileRanks([rank1, rank2, rank1], 0.5f);
            Check.Equal(2, ranks.Count);
            Check.True(ReferenceEquals(skill, ranks[rank1]));
            Check.True(ReferenceEquals(ranks[rank2], catalog.CompileRanks([rank2], 0.5f)[rank2]));
            Check.Equal(60u, ranks[rank2].Methods[0].Events.OfType<CompiledContact>().First().Flat);
            Check.Equal(11, ranks[rank2].Methods[0].Costs.Single().Amount);
            Check.Equal(12f, catalog.CompileRanks([rank1], 1f)[rank1].Methods[0].ReachMetres);
        }
        finally
        {
            File.Delete(index);
            foreach (int id in tables.Keys) File.Delete(TablePath(id));
            root.Delete();
        }
    }

    private static string Row(int id, params (int Column, string Value)[] fields)
    {
        var cells = new string[51];
        Array.Fill(cells, "0");
        cells[0] = cells[1] = id.ToString(CultureInfo.InvariantCulture);
        foreach (var (column, value) in fields) cells[column] = value;
        return string.Join('\t', cells);
    }

    private static string Event(int id, int phase, int code, int frame, int mode, string arg5 = "0", string arg6 = "0",
        string arg7 = "0") => Row(id, (1, phase.ToString(CultureInfo.InvariantCulture)),
        (2, code.ToString(CultureInfo.InvariantCulture)), (3, frame.ToString(CultureInfo.InvariantCulture)),
        (4, mode.ToString(CultureInfo.InvariantCulture)), (5, arg5), (6, arg6), (7, arg7));
}
