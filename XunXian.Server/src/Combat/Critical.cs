using System.Security.Cryptography;

namespace Server;

internal readonly record struct CriticalMethod(int Chance, int Physical, int Spell)
{
    // Rows arrive in execution order. Later nonzero entries replace the same branch.
    internal static Dictionary<(int Skill, int Branch), CriticalMethod> Compile(
        IEnumerable<(int Skill, int Stage, IReadOnlyList<int> Row)> stages,
        IReadOnlySet<int> series, Func<int, int, int> resolveValue)
    {
        var methods = new Dictionary<(int, int), CriticalMethod>();
        foreach (var (skill, stage, row) in stages)
        {
            if (skill < 2000) continue;
            var method = new CriticalMethod(resolveValue(row[48], 14),
                row.Count > 57 ? row[57] : 0, row.Count > 58 ? row[58] : 0);
            if (method == default) continue;
            int branch = series.Contains(skill) ? stage : skill is 4077 or 5028 or 3099 ? 1 : 0;
            methods[(skill, branch)] = method;
        }
        return methods;
    }
}

internal readonly record struct CriticalTarget(int Resistance, Func<int, int, int>? Modifier = null);

internal sealed class CriticalRoll(Func<int, int>? draw = null)
{
    private readonly Dictionary<int, int> samples = new();
    internal bool Landed { get; set; }

    // Table 88 puts the spell column first, opposite the fight stat IDs.
    internal static (int Physical, int Spell) NpcChances(IReadOnlyList<int> fight) =>
        (5 * fight[4] + fight[17], 4 * fight[6] + fight[16]);

    internal static int NpcCriticalResist(IReadOnlyList<int> fight) => 4 * fight[7] + fight[22];

    internal int Apply(int value, int stat, int chance, int bonus)
    {
        // Retries can recompute the threshold but must reuse this channel's sample.
        if (!samples.TryGetValue(stat, out int sample))
            samples[stat] = sample = draw?.Invoke(10000) ?? RandomNumberGenerator.GetInt32(10000);
        if (sample >= chance) return value;
        Landed = true;
        long scaled = value * (15000L + Math.Max(0, bonus));
        long result = Math.DivRem(scaled, 10000L, out long remainder);
        return checked((int)(remainder < 0 ? result - 1 : result));
    }

    internal int Player(int value, int stat, IReadOnlyDictionary<int, int> attrs,
        IReadOnlyList<int> gear, Func<int, int, int> modifier, CriticalMethod method,
        CriticalTarget? target = null)
    {
        int index = stat == 17 ? 0 : 2;
        int primary = attrs.GetValueOrDefault(index + 3) + gear[index] + modifier(0, index);
        // Python rounds only the factor to float32 before multiplying in double precision.
        double factor = (float)(1 + modifier(1, index) / 10000.0);
        int baseChance = Math.Max(0, (int)(primary * factor)) * (stat == 17 ? 5 : 4);
        return Resolve(value, stat, baseChance, modifier, method, target?.Resistance ?? 0,
            target?.Modifier, healing: target is null, player: true);
    }

    internal int Resolve(int value, int stat, int baseChance, Func<int, int, int> modifier,
        CriticalMethod method = default, int resistance = 0, Func<int, int, int>? defending = null,
        bool healing = false, bool player = false)
    {
        bool physical = stat == 17;
        int chance = baseChance + modifier(1, stat) + method.Chance;
        if (!player) chance += (physical ? 5 : 4) * modifier(0, physical ? 0 : 2);
        int bonus = modifier(1, stat + 2);
        if (!healing)
        {
            chance -= resistance + 4 * (defending?.Invoke(0, 3) ?? 0) + (defending?.Invoke(1, 21) ?? 0);
            bonus += (physical ? method.Physical : method.Spell) - (defending?.Invoke(1, 68) ?? 0);
        }
        return Apply(value, stat, chance, bonus);
    }
}

internal sealed class HealingRoll(Func<int, int>? draw = null)
{
    internal int? Luck { get; set; }
    internal CriticalRoll Critical { get; private set; } = new(draw);

    internal void Advance()
    {
        Luck = null;
        Critical = new(draw);
    }
}
