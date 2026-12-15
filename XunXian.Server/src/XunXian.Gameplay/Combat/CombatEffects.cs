using Server;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Combat;

public sealed record StateCounter(int Initial, IReadOnlyList<(int Before, int After)> Changes, HashSet<int> Members)
{
    public static StateCounter Read(TableManager manager, int group)
    {
        var root = manager.Table(205).Row(group).Cells;
        int family = TableReader.ParseInt(root[6]);
        var before = (int[])TableReader.TypedValue(root[14], 4)!;
        var after = (int[])TableReader.TypedValue(root[15], 4)!;
        if (family <= 0 || root[13] != "1" || before.Length == 0 || before.Length != after.Length
            || before.Distinct().Count() != before.Length || before.Min() <= 0 || after.Min() <= 0)
        {
            throw new InvalidOperationException($"invalid state transitions {group}");
        }

        var changes = before.Zip(after, (b, a) => (b, a)).ToArray();
        var members = new HashSet<int>(before);
        members.UnionWith(after);
        members.Add(group);
        int initial = group;
        foreach (int key in members)
        {
            var state = manager.Table(205).Row(key).Cells;
            var children = (int[])TableReader.TypedValue(state[3], 4)!;
            if (children.Length != 1) throw new InvalidOperationException($"unsupported counter member {key}");
            int child = children[0];
            var row = manager.Table(204).Row(child).Cells;
            bool isInit = row[2] == "-2" && key == group && !before.Contains(key) && !after.Contains(key);
            if (child <= 0 || state[6] != root[6] || (row[2] != "-1" && !isInit))
            {
                throw new InvalidOperationException($"unsupported counter member {key}");
            }
            if (row[2] == "-2") initial = 0;
        }
        return new StateCounter(initial, changes, members);
    }
}

public sealed record TimedShield(int Capacity, int Marker, int Delay, int HealPercent)
{
    public static (int Duration, TimedShield Shield) Read(TableManager manager, int group)
    {
        (IReadOnlyList<string> Row, int Marker) ReadStage(int key, bool active)
        {
            var family = manager.Table(205).Row(key).Cells;
            var children = (int[])TableReader.TypedValue(family[3], 4)!;
            if (children.Length != 1 || children[0] <= 0 || family[13] != "1")
                throw new InvalidOperationException($"unsupported shield stage: {key}");
            var row = manager.Table(204).Row(children[0]).Cells;
            return (row, TableReader.ParseInt(string.IsNullOrWhiteSpace(family[16]) ? "0" : family[16]));
        }

        var (root, marker) = ReadStage(group, active: true);
        var (wait, heal) = ReadStage(marker, active: false);
        var (pulse, _) = ReadStage(heal, active: false);
        var trait = manager.Table(203).Row(TableReader.ParseInt(root[3])).Cells;
        int duration = TableReader.ParseInt(root[2]);
        int amount = TableReader.ParseInt(root[4]);
        int delay = TableReader.ParseInt(wait[2]);
        int percent = TableReader.ParseInt(pulse[13]);

        if (group == marker || marker == heal || group == heal
            || Math.Min(Math.Min(duration, amount), Math.Min(delay, percent)) <= 0
            || trait[13] != "1" || pulse[2] != "-2" || pulse[12] != "1" || percent > 100)
        {
            throw new InvalidOperationException($"unsupported shield effect: {group}");
        }
        return (duration, new TimedShield(amount, marker, delay, percent));
    }
}

public sealed record CombatEffectSpec(
    int Group,
    int Family,
    int Category,
    int? DurationSeconds,
    IReadOnlyDictionary<(int Kind, int Attr), int> Modifiers,
    IReadOnlySet<int> ImmuneCategories);

public sealed class ShieldBalance
{
    public int Remaining { get; private set; }
    public List<int> Absorbed { get; } = [];
    public bool Broken { get; private set; }
    public int? PrimaryDamage { get; private set; }

    public ShieldBalance(int remaining) => Remaining = remaining;

    public int AbsorbPrimary(int damage)
    {
        PrimaryDamage = Absorb(damage);
        return PrimaryDamage.Value;
    }

    public int Absorb(int damage)
    {
        if (damage <= 0 || Remaining <= 0) return damage;
        int taken = Math.Min(damage, Remaining);
        Absorbed.Add(taken);
        Remaining -= taken;
        Broken = damage > taken;
        return damage - taken;
    }
}

public sealed class CombatEffectContext
{
    public TableManager Manager { get; }
    public int SpeedFloor { get; init; } = -8000;
    public Dictionary<int, CombatEffectSpec> EffectsByGroup { get; } = [];
    public Dictionary<int, int> SkillTraits { get; } = [];
    public Dictionary<int, IReadOnlySet<int>> CastForbidden { get; } = [];
    public Func<int, int>? ResistanceDraw { get; set; }

    public CombatEffectContext(TableManager manager) => Manager = manager;
}

public static class CombatEffectMath
{
    public const double ContactEpsilon = 1e-8;
    public static readonly IReadOnlySet<int> DispellableDebuffs = new HashSet<int> { 1, 2, 3, 4, 5 };

    public static Dictionary<int, (int Serial, double Deadline)> LiveEffects(
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double at)
    {
        double deadline = at + ContactEpsilon;
        var result = new Dictionary<int, (int Serial, double Deadline)>();
        foreach (var kv in active)
        {
            if (kv.Value.Deadline > deadline) result[kv.Key] = kv.Value;
        }
        return result;
    }

    public static int Modifier(
        CombatEffectContext context,
        IEnumerable<int> activeGroups,
        int kind,
        int attr)
    {
        int total = 0;
        foreach (int g in activeGroups)
        {
            if (context.EffectsByGroup.TryGetValue(g, out var spec)
                && spec.Modifiers.TryGetValue((kind, attr), out int delta))
            {
                total += delta;
            }
        }
        return total;
    }

    public static int IncomingBonus(
        CombatEffectContext context,
        IEnumerable<int> defendingGroups,
        IEnumerable<int> attackingGroups,
        int initial = 0)
    {
        int value = initial;
        value += (10000 + value) * Modifier(context, defendingGroups, 1, 36) / 10000;
        value += (10000 + value) * Modifier(context, defendingGroups, 1, 70) / 10000;
        value += (10000 + value) * Modifier(context, attackingGroups, 1, 38) / 10000;
        return value;
    }

    public static int AdjustedManaCost(CombatEffectContext context, IEnumerable<int> states, int cost)
    {
        if (cost <= 1) return cost;
        var groupList = states as IReadOnlyCollection<int> ?? states.ToArray();
        float baseCost = cost + Modifier(context, groupList, 0, 31);
        float first = baseCost * (1f + Modifier(context, groupList, 1, 31) / 10000f);
        return Math.Max(1, (int)(first * (1f + Modifier(context, groupList, 1, 65) / 10000f)));
    }

    public static double MovementFactor(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double? now = null,
        int extra = 0)
    {
        var groups = now.HasValue ? LiveEffects(active, now.Value).Keys : (IEnumerable<int>)active.Keys;
        int change = Modifier(context, groups, 1, 28) + extra;
        if (change == 0) return 1.0;
        return 1.0 + Math.Max(context.SpeedFloor, change) / 10000.0;
    }

    public static int PrimaryStat(CombatEffectContext context, IEnumerable<int> active, int index, int baseValue)
    {
        var groupList = active as IReadOnlyCollection<int> ?? active.ToArray();
        int value = baseValue + Modifier(context, groupList, 0, index);
        int rate = Modifier(context, groupList, 1, index);
        if (rate != 0)
        {
            value = (int)(value * (1f + rate / 10000f));
        }
        return Math.Max(0, value);
    }

    public static int PlayerPhysicalPower(
        CombatEffectContext context,
        IReadOnlyDictionary<int, int> attrs,
        IReadOnlyDictionary<int, int> equipment,
        IEnumerable<int> active)
    {
        var groupList = active as IReadOnlyCollection<int> ?? active.ToArray();
        int strength = PrimaryStat(context, groupList, 0, attrs.GetValueOrDefault(3, 0) + equipment.GetValueOrDefault(0, 0));
        int attack = Math.Max(0, strength + attrs[1] + Modifier(context, groupList, 0, 16));
        attack = attack * Math.Max(0, 10000 + Modifier(context, groupList, 1, 16)) / 10000;
        int damage = attack / 5 + equipment.GetValueOrDefault(14, 0) + Modifier(context, groupList, 0, 14);
        return Math.Max(0, damage * (10000 + Modifier(context, groupList, 1, 14)) / 10000);
    }

    public static int ResistedSeconds(int duration, int strength, int resistance, int level, Func<int, int> draw)
    {
        if (duration <= 2) return duration;
        int levelGap = strength > 0 ? level - strength : 0;
        int resistGap = strength > 0 ? resistance - strength : 0;
        int chance = Math.Min(50, resistance) + Math.Clamp(resistGap, -15, 15) + Math.Clamp(levelGap, -15, 15);
        if (draw(100) >= Math.Clamp(chance, 0, 99)) return duration;
        int spread = Math.Clamp(resistance - strength + 50, 0, 100);
        int percent = Math.Min(80, Math.Clamp(levelGap, 0, 20) + (spread > 0 ? draw(spread) : 0));
        return Math.Max(2, duration - 1 - (duration - 1) * percent / 100);
    }

    public static int StateRecovery(int maximum, int amount, bool percent)
    {
        if (percent)
        {
            return (int)((long)maximum * amount / 100);
        }
        return amount;
    }

    public static HashSet<int> CastStateGroups(TableManager manager, string? references)
    {
        var result = new HashSet<int>();
        if (string.IsNullOrWhiteSpace(references)) return result;
        foreach (int r in (int[])TableReader.TypedValue(references, 4)!)
        {
            if (r > 100000)
            {
                try
                {
                    var binding = manager.Table(208).Row(r - 100000).Cells[2];
                    if (!string.IsNullOrWhiteSpace(binding))
                    {
                        result.UnionWith((int[])TableReader.TypedValue(binding, 4)!);
                    }
                }
                catch (KeyNotFoundException)
                {
                }
            }
            else if (r > 0)
            {
                result.Add(r);
            }
        }
        return result;
    }

    public static int CleanseEffects(
        CombatEffectContext context,
        IDictionary<int, (int Serial, double Deadline)> active,
        IReadOnlySet<int>? categories = null,
        int? limit = null,
        IReadOnlySet<int>? groups = null)
    {
        categories ??= DispellableDebuffs;
        int maxRemove = limit is > 0 ? limit.Value : 100;
        int removed = 0;
        foreach (int group in active.Keys.OrderBy(x => x).ToArray())
        {
            int cat = context.EffectsByGroup.TryGetValue(group, out var spec) ? spec.Category : 0;
            if ((groups != null && groups.Contains(group)) || (categories.Count > 0 && categories.Contains(cat)))
            {
                active.Remove(group);
                removed++;
                if (removed == maxRemove) break;
            }
        }
        return removed;
    }

    public static void ReplaceEffect(
        CombatEffectContext context,
        IDictionary<int, (int Serial, double Deadline)> active,
        CombatEffectSpec effect)
    {
        foreach (int g in active.Keys.ToArray())
        {
            if (context.EffectsByGroup.TryGetValue(g, out var other) && other.Family == effect.Family)
            {
                active.Remove(g);
            }
        }
    }
}
