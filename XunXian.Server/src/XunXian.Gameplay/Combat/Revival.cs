using System.Globalization;

namespace Server;

internal readonly record struct RevivalOffer(long Caster, (double X, double Y, double Z) Position,
    int Navigation, int HealthPercent = 0);

internal readonly record struct RevivalSkill(double Reach, int CooldownGroup, int Cooldown, int Cost,
    double CostDelay, double ReleaseDelay, double RepeatDelay, bool AutoApproach, double ContactReach)
{
    internal int Damage => 0;
    internal int Mode => 0;
    internal double TravelPerStep => 0;
    internal int Resource => 8;
}

internal sealed class Revival
{
    private const double StepSeconds = WorldClock.StepMs / 1000.0;
    private static readonly (int Career, int Skill, int Base)[] Definitions =
    [
        (4, 3035, 3005), (4, 3025, 3005), (7, 5023, 5033), (7, 5024, 5033), (8, 5012, 5005)
    ];

    internal static IEnumerable<int> ReviveSkills => Definitions.Select(d => d.Skill);
    internal Dictionary<int, RevivalSkill> Skills { get; } = new();
    internal HashSet<int> PeaceOnly { get; } = new();

    private static int Number(string raw) => int.Parse(raw, CultureInfo.InvariantCulture);

    internal static Revival Compile<T>(Func<int, int, IReadOnlyList<string>> row,
        double metresPerYard, IDictionary<(int Career, int Skill), T> requirements)
    {
        int Cooldown(string raw)
        {
            int value = raw.Length == 0 ? 0 : Number(raw);
            if (value >= 0) return value;
            // Negative cooldowns reference the first rank in a talent bank.
            int talent = -(value % 100000) - 10000;
            if (talent is <= 0 or >= 10000)
                throw new InvalidDataException($"Unsupported starter talent {raw}");
            return Array.ConvertAll(row(206, talent)[13].Split('*'), Number)[0];
        }

        var revival = new Revival();
        foreach (var (career, key, baseSkill) in Definitions)
        {
            int table = key / 1000 == 3 ? 193 : 187;
            var group = row(table, key);
            var stages = group[2].Split('*');
            if (stages.Length != 3) throw new InvalidDataException($"Expected three stages for revival {key}");
            var start = row(table + 1, Number(stages[0]));
            var chant = row(table + 1, Number(stages[1]));
            var end = row(table + 1, Number(stages[2]));
            var events = end[2].Split('*').Select(id => row(table + 2, Number(id)))
                .Where(e => e[2] == "20002").ToArray();
            if (events.Length != 1 || events[0][4] != "100" || events[0][5] != "20" ||
                end[39] != "-20001" || group[10] != "2048" || group[23] != "5")
                throw new InvalidDataException($"Unexpected revival {key}");

            if (group[24] == "1") revival.PeaceOnly.Add(key);
            long prior = (long)Number(start[6]) + Number(chant[6]);
            revival.Skills[key] = new RevivalSkill(Number(start[10]) * metresPerYard,
                Number(group[20]), Cooldown(group[21]), Number(row(209, key)[11]),
                prior * StepSeconds, (prior + Number(events[0][3])) * StepSeconds,
                (prior + Number(end[6])) * StepSeconds, (Number(group[5]) & 2) != 0,
                Number(end[10]) * metresPerYard);
            requirements[(career, key)] = requirements[(career, baseSkill)];
        }
        return revival;
    }
}
