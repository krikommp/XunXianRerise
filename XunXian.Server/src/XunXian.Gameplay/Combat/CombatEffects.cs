using Server;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Combat;

public sealed record StateCounter(int Initial, IReadOnlyList<(int Before, int After)> Changes, HashSet<int> Members)
{
    public static StateCounter Read(TableManager manager, int group)
    {
        var root = StateGroupRow.Read(manager, group);
        int family = root.Family;
        var before = root.BeforeTransitions;
        var after = root.AfterTransitions;
        if (family <= 0 || !root.IsStackableFlag || before.Length == 0 || before.Length != after.Length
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
            var state = StateGroupRow.Read(manager, key);
            var children = state.ChildIds;
            if (children.Length != 1) throw new InvalidOperationException($"unsupported counter member {key}");
            int child = children[0];
            var row = StateDataRow.Read(manager, child).Row.Cells;
            bool isInit = row[2] == "-2" && key == group && !before.Contains(key) && !after.Contains(key);
            if (child <= 0 || state.Family != root.Family || (row[2] != "-1" && !isInit))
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
        (string[] Row, int Marker) ReadStage(int key, bool active)
        {
            var family = StateGroupRow.Read(manager, key);
            var children = family.ChildIds;
            if (children.Length != 1 || children[0] <= 0 || !family.IsStackableFlag)
                throw new InvalidOperationException($"unsupported shield stage: {key}");
            var row = StateDataRow.Read(manager, children[0]).Row.Cells;
            return (row, family.Marker);
        }

        var (root, marker) = ReadStage(group, active: true);
        var (wait, heal) = ReadStage(marker, active: false);
        var (pulse, _) = ReadStage(heal, active: false);
        var trait = manager.Table(KnownTableIds.StateTrait).Row(TableReader.ParseInt(root[3])).Cells;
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
    public static readonly IReadOnlySet<int> DispellableDebuffs = new HashSet<int> { 1, 2, 3, 4, 5, 6, 7 };
    public static readonly IReadOnlySet<int> DispellableBuffs = new HashSet<int> { 11, 12, 13, 14, 15, 16, 17 };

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
            return (int)(float)((double)maximum * amount / 100.0);
        }
        return amount;
    }

    public static HashSet<int> CastStateGroups(TableManager manager, string? references)
    {
        var result = new HashSet<int>();
        if (string.IsNullOrWhiteSpace(references)) return result;
        foreach (int r in TableReader.ParseIntArray(references))
        {
            if (r > 100000)
            {
                try
                {
                    var binding = manager.Table(KnownTableIds.StateBinding).Row(r - 100000).Cells[2];
                    if (!string.IsNullOrWhiteSpace(binding))
                    {
                        result.UnionWith(TableReader.ParseIntArray(binding));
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

    public static int EffectCategory(CombatEffectContext context, int group)
    {
        if (context.Manager.Tables.TryGetValue(KnownTableIds.StateGroup, out var table)
            && table.ByKey.TryGetValue(group, out var row))
        {
            return new StateGroupRow(row).Category;
        }
        return context.EffectsByGroup.TryGetValue(group, out var spec) ? spec.Category : 0;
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
            if ((groups != null && groups.Contains(group))
                || (categories.Count > 0 && categories.Contains(EffectCategory(context, group))))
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

    public static IEnumerable<(StateDataRow Child, StateTraitRow Trait)> StateChildren(
        CombatEffectContext context,
        int group,
        double remaining)
    {
        if (!context.Manager.Tables.TryGetValue(KnownTableIds.StateGroup, out var groupTable)
            || !groupTable.ByKey.TryGetValue(group, out var rawGroup))
            yield break;

        var gRow = new StateGroupRow(rawGroup);
        context.EffectsByGroup.TryGetValue(group, out var effect);
        foreach (int childId in gRow.ChildIds)
        {
            if (childId <= 0) continue;
            if (!context.Manager.Tables.TryGetValue(KnownTableIds.StateData, out var dataTable)
                || !dataTable.ByKey.TryGetValue(childId, out var rawChild))
                continue;
            var child = new StateDataRow(rawChild);
            int seconds = child.DurationSeconds;
            if (effect?.DurationSeconds is > 0 && seconds > 0 && seconds < effect.DurationSeconds.Value
                && remaining <= effect.DurationSeconds.Value - seconds)
            {
                continue;
            }
            if (child.TraitId > 0
                && context.Manager.Tables.TryGetValue(KnownTableIds.StateTrait, out var traitTable)
                && traitTable.ByKey.TryGetValue(child.TraitId, out var rawTrait))
            {
                yield return (child, new StateTraitRow(rawTrait));
            }
        }
    }

    public static IEnumerable<StateTraitRow> LiveBases(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double now)
    {
        foreach (var (group, (_, until)) in active)
        {
            if (until <= now) continue;
            foreach (var (_, trait) in StateChildren(context, group, until - now))
                yield return trait;
        }
    }

    public static (bool Physical, bool Spell)? DamageChannels(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double now)
    {
        bool physical = true, spell = true;
        foreach (var trait in LiveBases(context, active, now))
        {
            if (trait.RejectsImpact) return null;
            physical &= !trait.IgnoresPhysical;
            spell &= !trait.IgnoresSpell;
        }
        return (physical, spell);
    }

    public static int SpellResistance(CombatEffectContext context, IEnumerable<int> active, int baseValue = 0)
    {
        var list = active as IReadOnlyCollection<int> ?? active.ToArray();
        int value = baseValue + Modifier(context, list, 0, 29);
        return Math.Max(0, value * (10000 + Modifier(context, list, 1, 29)) / 10000);
    }

    public static bool BlocksMotion(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double now) =>
        LiveBases(context, active, now).Any(t => t.BlocksMotion);

    public static bool BlocksCast(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double now,
        IReadOnlySet<int>? exceptions = null)
    {
        if (!LiveBases(context, active, now).Any(t => t.BlocksCast)) return false;
        if (exceptions == null || exceptions.Count == 0) return true;
        return !active.Any(kv => exceptions.Contains(kv.Key) && kv.Value.Deadline > now);
    }

    public static bool ResistsPosture(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        double now) =>
        LiveBases(context, active, now).Any(t => t.ResistsPosture);

    public static bool BreaksOnHit(CombatEffectContext context, int group)
    {
        if (!context.Manager.Tables.TryGetValue(KnownTableIds.StateGroup, out var table)
            || !table.ByKey.TryGetValue(group, out var row))
            return false;
        return new StateGroupRow(row).BreaksOnHit;
    }

    public static bool ResistsEffect(
        CombatEffectContext context,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        int group,
        double now)
    {
        if (active.Count == 0) return false;
        int category = StateGroupRow.Read(context.Manager, group).Category;
        foreach (var (source, (_, end)) in active)
        {
            if (end <= now) continue;
            foreach (var (child, trait) in StateChildren(context, source, end - now))
            {
                int param = child.Amount;
                if (trait.ImmuneCategory != 0)
                {
                    int targetCat = param != 0 ? param : trait.ImmuneCategory;
                    if (targetCat == -10 || targetCat == category) return true;
                }
                if (end > now + ContactEpsilon && trait.ExclusionSpec != 0)
                {
                    int val = param != 0 ? param : trait.ExclusionSpec;
                    if (val > 100000)
                    {
                        if (!CastStateGroups(context.Manager, val.ToString()).Contains(group))
                            return true;
                    }
                    else if (val == group || (val == -1 && group == source))
                    {
                        return true;
                    }
                }
            }
        }
        return active.Any(kv => kv.Value.Deadline > now
            && context.EffectsByGroup.TryGetValue(kv.Key, out var spec)
            && spec.ImmuneCategories.Contains(category));
    }
}

public sealed record VitalLoss(int IntervalSeconds, int Health, int Mana, int Stamina, bool Percent, bool Control)
{
    private static readonly int[] ControlAllowedTraits = [6, 7, 8, 9, 28, 30, 31];

    public static VitalLoss Read(StateDataRow child, TableManager manager)
    {
        var cells = child.Row.Cells;
        string Cell(int index) => index < cells.Length ? cells[index] : "";
        static bool IsEmptyOrZero(string value) => string.IsNullOrEmpty(value) || value == "0";
        static bool IsEmptyZeroOrStar(string value) => IsEmptyOrZero(value) || value == "*";

        int interval = child.IntervalSeconds;
        int life = -child.HealthDelta;
        int mana = -child.ManaDelta;
        int stamina = -child.StaminaDelta;
        string modeCell = Cell(12);
        bool hasUnsupportedChild = !IsEmptyZeroOrStar(Cell(4))
            || !IsEmptyZeroOrStar(Cell(9))
            || !IsEmptyZeroOrStar(Cell(11))
            || !IsEmptyZeroOrStar(Cell(15));
        for (int i = 17; !hasUnsupportedChild && i < cells.Length; i++)
        {
            if (!IsEmptyZeroOrStar(cells[i])) hasUnsupportedChild = true;
        }
        if (interval <= 0 || Math.Min(life, Math.Min(mana, stamina)) < 0 || (life == 0 && mana == 0 && stamina == 0)
            || (modeCell is not ("" or "0" or "1"))
            || hasUnsupportedChild)
        {
            string label = cells.Length > 1 ? cells[1] : cells[0];
            throw new InvalidOperationException($"unsupported periodic loss: {label}");
        }

        bool control = false;
        if (child.TraitId > 0)
        {
            var traitRow = StateTraitRow.Read(manager, child.TraitId);
            var baseCells = traitRow.Row.Cells;
            control = traitRow.CellInt(7) != 0 && traitRow.CellInt(8) != 0;
            bool allowSlow = !control && baseCells.Length > 26 && baseCells[26] == "1"
                && child.ModifierSpec.StartsWith("1*28*-", StringComparison.Ordinal);
            bool allowExclusion = !control && baseCells.Length > 17 && baseCells[17] == "-1";
            for (int i = 4; i < baseCells.Length; i++)
            {
                if (IsEmptyOrZero(baseCells[i])) continue;
                bool allowed = control
                    ? Array.IndexOf(ControlAllowedTraits, i) >= 0
                    : i == 30 || (allowSlow && i == 26) || (allowExclusion && i == 17);
                if (!allowed)
                    throw new InvalidOperationException($"unsupported periodic trait: {child.TraitId}");
            }
        }
        return new VitalLoss(interval, life, mana, stamina, child.IsPercent, control);
    }

    public (int Health, int Mana, int Stamina) Amounts(int maxHp, int maxMp, int maxStamina)
    {
        int Calc(int value, int maximum) => Percent ? (int)((float)value * maximum / 100f) : value;
        return (Calc(Health, maxHp), Calc(Mana, maxMp), Calc(Stamina, maxStamina));
    }
}

public sealed record StateDispel(int Limit, IReadOnlySet<int> Categories, IReadOnlySet<int> Groups)
{
    public static StateDispel Compile(TableManager? manager, string[] ev, int limit)
    {
        if (limit < 0) throw new InvalidOperationException($"unresolved dispel limit {ev[0]}");
        string mode = ev[5];
        int value = TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[6]) ? "0" : ev[6]);
        if (mode == "0" && value > 0)
            return new StateDispel(limit, new HashSet<int>(), new HashSet<int> { value });
        if (mode == "1" && value > 0 && manager != null)
            return new StateDispel(limit, new HashSet<int>(), new HashSet<int>(StateBindingRow.Read(manager, value).StateGroups));
        if (mode == "2" && value is 0 or 1)
            return new StateDispel(limit, value == 0 ? CombatEffectMath.DispellableBuffs : CombatEffectMath.DispellableDebuffs, new HashSet<int>());
        if (mode == "3" && value >= 0)
            return new StateDispel(limit, new HashSet<int> { value }, new HashSet<int>());
        throw new InvalidOperationException($"unsupported dispel {ev[0]}");
    }

    public int Apply(CombatEffectContext context, IDictionary<int, (int Serial, double Deadline)> active) =>
        CombatEffectMath.CleanseEffects(context, active, Categories, Limit, Groups);
}
