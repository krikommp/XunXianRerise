namespace Server;

static class SeriesTests
{
    [Test(RequiresEnvironment="XX_MAIN_ROOT")]
    static void registered_series_stages()
    {
        var bank=Series.Load(ResourceCatalog.Read(Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!));
        Check.Equal(7,bank.Skills.Count);
        Check.True(bank.Stages.Values.All(s=>s.Length==3));
    }

    internal sealed class Fixture
    {
        internal readonly Dictionary<(int, int), string[]> Rows = new();
        internal readonly Dictionary<(int, int), int> Requirements = new()
        {
            [(1, 2015)] = 1, [(4, 3005)] = 4, [(5, 4014)] = 5, [(6, 4001)] = 6,
            [(7, 5033)] = 7, [(8, 5005)] = 8, [(9, 4071)] = 9
        };
        internal readonly List<(int State, IReadOnlyList<string> Child, int Duration)> Effects = new();
        internal readonly List<int> Launches = new();

        internal Fixture()
        {
            void Add(int table, int key, params (int Index, string Value)[] fields)
            {
                var cells = Rows[(table, key)] = Enumerable.Repeat("", 46).ToArray();
                foreach (var (index, value) in fields) cells[index] = value;
            }

            foreach (int key in new[] { 2045, 3069, 4044, 4045, 5053, 5054, 4079 })
            {
                int table = (key / 1000) switch { 2 => 190, 3 => 193, 4 => 184, _ => 187 };
                Add(table, key, (2, "1*2*3*4"), (5, key == 2045 ? "6" : "1"), (6, "72"),
                    (10, "2048"), (20, "12"), (21, "-100300"));
                Add(209, key, (2, key == 2045 ? "" : "95"), (8, "10"), (11, "3"), (12, "4"),
                    (16, "7"), (20, "20"), (21, "99"), (24, "5"), (25, "6"), (29, "8"),
                    (33, "30"), (37, "7"), (38, "8"), (42, "9"));
            }
            foreach (int table in new[] { 190, 193, 184, 187 })
            {
                Add(table + 1, 1, (6, "2"), (10, "8"), (table == 190 ? 40 : 39, "-20001"));
                Add(table + 1, 2, (2, "9*10"), (6, "4"), (11, "3"), (17, "2"), (32, "-100120"),
                    (33, "-20001"), (34, "-5"), (45, "-20001"));
                Add(table + 1, 3, (2, "11"), (6, "5"), (11, "2"), (16, "5"), (17, "8"),
                    (18, "3"), (19, "61"), (20, "100"), (32, "45"), (33, "12"), (34, "-100140"));
                Add(table + 1, 4, (2, "12"), (6, "6"), (11, "1"), (19, table == 190 ? "9107" : "8109"),
                    (20, "100"), (34, "-100000"));
                Add(table + 2, 9, (2, "123"));
                Add(table + 2, 10, (2, "10001"), (3, "1"), (5, "6"), (7, "2"));
                Add(table + 2, 11, (2, "10002"), (3, "2"), (4, "70"), (7, "4"));
                Add(table + 2, 12, (2, "20018"), (3, "99"));
            }
            Add(226, 70, (2, "1*2"), (3, "2"), (8, "1.1"));
            Add(227, 1, (1, "0"), (2, "10001"), (3, "1"), (5, "1"));
            Add(227, 2, (1, "4"), (2, "10002"), (4, "71"));
            Add(199, 71, (2, "3"), (3, "0"));
            Add(200, 3, (1, "0"), (2, "10001"), (3, "7"), (5, "9"));
            foreach (int id in new[] { 61, 9107, 8109 }) Add(205, id, (3, "0*80*-1*81"), (4, "2"));
            Add(204, 80, (2, "4"), (10, "3"), (13, "-15"), (19, "2*70"));
            Add(204, 81, (2, "10"));
        }

        internal Series Compile() => Series.Compile((table, key) => Rows[(table, key)], .5, Requirements,
            (method, table) =>
            {
                Check.True(ReferenceEquals(Rows[(table - 1, 4)], method));
                Launches.Add(table);
                return (.25, 13);
            }, (state, child, duration) => Effects.Add((state, child, duration)));
    }

    [Test]
    static void IndependentStageDeliveryAndStateEvents()
    {
        var fixture = new Fixture();
        var result = fixture.Compile();
        Check.True(fixture.Launches.SequenceEqual(new[] { 192, 195, 186, 186, 189, 189, 186 }));
        var stages = result.Stages[2045];
        Check.Equal(new SeriesStage(.12, 0, 0, 3, 3, 120, -5, 0, 0, .08, 0, true, false), stages[0]);
        Check.Equal(new SeriesStage(.32, .28, (double)1.1f, 4.5, 2, 45, 140, 12, 61, .12, 8, false, true), stages[1]);
        Check.Equal(new SeriesStage(.69, 0, 13, 0, 1, 0, 0, 0, 9107, 0, 0, false, false), stages[2]);
        Check.Equal(7, fixture.Effects.Count);
        Check.True(fixture.Effects.All(e => e.State == 61 && ReferenceEquals(e.Child, fixture.Rows[(204, 80)]) && e.Duration == 10));
        Check.True(result.Control.SetEquals([61]));
        Check.Equal(7, result.DamageStates.Count);
        Check.Equal(new SeriesDamageState(9107, 10, 3, 15, 2, 70, 0), result.DamageStates[(2045, 0)].Single());
        Check.Equal(8109, result.DamageStates[(3069, 0)].Single().Group);
    }

    [Test]
    static void RankColumnsAndBaseRequirements()
    {
        var fixture = new Fixture();
        var result = fixture.Compile();
        Check.Equal(7, result.Skills.Count);
        foreach (var (career, key) in new[] { (1, 2045), (4, 3069), (5, 4044), (6, 4045), (7, 5053), (8, 5054), (9, 4079) })
        {
            Check.Equal(career, fixture.Requirements[(career, key)]);
            var skill = result.Skills[key];
            Check.Equal((4d, 12, 300, .12, .68), (skill.Reach, skill.CooldownGroup, skill.Cooldown, skill.ReleaseDelay, skill.RepeatDelay));
            Check.Equal((120, 140, career == 1 ? 100 : 95), (skill.PhysicalPercent, skill.SpellPercent, skill.SpellScaling));
            Check.Equal(career == 1, skill.AutoApproach);
            Check.Equal(career == 1 ? 9 : 8, skill.Resource);
            int cost = career == 1 ? 4 : 3;
            Check.Equal((10, cost), (skill.Damage, skill.Cost));
            Check.Equal((20, cost + 2), skill.HigherRanks[0]);
            Check.Equal((30, cost + 4), skill.HigherRanks[1]);
            for (int rank = 1; rank <= 3; rank++) Check.Equal(6 + rank, result.ExtraThreat[(key, rank)]);
        }
    }

    [Test]
    static void RejectMalformedSeries()
    {
        static void Reject(int table, int key, int index, string value)
        {
            var fixture = new Fixture();
            fixture.Rows[(table, key)][index] = value;
            try { fixture.Compile(); }
            catch (InvalidDataException) { return; }
            throw new Exception($"Accepted invalid series field {table}/{key}/{index}");
        }
        Reject(190, 2045, 2, "1*2*3");
        Reject(191, 1, 40, "0");
        Reject(192, 9, 2, "10002");
        Reject(226, 70, 8, "0");
        Reject(227, 2, 4, "70");
        Reject(199, 71, 3, "2");
        Reject(191, 3, 20, "99");
        Reject(205, 61, 3, "0*-1");
        Reject(204, 80, 19, "2");
    }
}
