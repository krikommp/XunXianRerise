using Server;
using XunXian.Gameplay.Skills;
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
        var defenders = defendingGroups as IReadOnlyCollection<int> ?? defendingGroups.ToArray();
        int value = initial;
        value += (int)FloorBasisPoints((10000L + value) * Modifier(context, defenders, 1, 36));
        value += (int)FloorBasisPoints((10000L + value) * Modifier(context, defenders, 1, 70));
        value += (int)FloorBasisPoints((10000L + value) * Modifier(context, attackingGroups, 1, 38));
        return value;
    }

    private static long FloorBasisPoints(long value) => value / 10000 - (value % 10000 < 0 ? 1 : 0);

    public static int MaximumHealth(CombatEffectContext context, int baseHealth, IEnumerable<int> groups, int? body = null)
    {
        var active = groups as IReadOnlyCollection<int> ?? groups.ToArray();
        long bodyChange = Modifier(context, active, 0, 1);
        if (body is int baseBody)
        {
            int rate = Modifier(context, active, 1, 1);
            long bodyWithFlat = baseBody + bodyChange;
            long adjusted = rate == 0 ? bodyWithFlat : (long)(bodyWithFlat * (double)(float)(1 + rate / 10000.0));
            bodyChange = Math.Max(0L, adjusted) - baseBody;
        }
        long health = baseHealth + 10 * bodyChange + Modifier(context, active, 0, 4);
        return (int)FloorBasisPoints(health * (10000L + Modifier(context, active, 1, 4)));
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
        return Math.Max(2, duration - 1 - (int)((duration - 1L) * percent / 100));
    }

    public static (int FinalSeconds, int SavedSeconds) StateDuration(
        CombatEffectContext context, int group, int seconds,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> active, double now,
        int level = 0, IReadOnlyList<int>? baseResistances = null, bool isPlayer = false)
    {
        var draw = context.ResistanceDraw;
        if (seconds <= 2 || seconds == int.MaxValue || draw is null) return (seconds, 0);
        var state = StateGroupRow.Read(context.Manager, group);
        int category = state.Category;
        if (category is < 1 or > 4) return (seconds, 0);

        int innate = baseResistances is { Count: > 0 } ? baseResistances[category - 1] : 0;
        var live = active.Where(entry => entry.Value.Deadline > now).Select(entry => entry.Key);
        int resistance = (int)Math.Clamp((long)innate + Modifier(context, live, 0, 8 + category),
            0, isPlayer ? 300 : 3000);
        int final = ResistedSeconds(seconds, state.Strength, resistance, level, draw);
        return (final, seconds - final);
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

    public static int TraitRejection(
        CombatEffectContext context, IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        int skill, double now, Func<int, bool, bool, int>? attackRejection = null)
    {
        int flags = context.SkillTraits.GetValueOrDefault(skill);
        bool physical = false, spell = false;
        foreach (var (group, (_, until)) in active)
        {
            if (until <= now) continue;
            foreach (var (child, trait) in StateChildren(context, group, until - now))
            {
                int bit = trait.CellInt(36);
                if (bit != 0)
                {
                    if (child.Row.Cells[4].Length != 0) bit = child.Amount;
                    if (bit is > 0 and < 31 && (flags & (1 << bit)) != 0) return 0xDD;
                }
                physical |= trait.ForbidsPhysical;
                spell |= trait.ForbidsSpell;
            }
        }
        return physical || spell ? attackRejection?.Invoke(skill, physical, spell) ?? 0 : 0;
    }

    public static int SkillRejectionCode(
        CombatEffectContext context, IReadOnlyDictionary<int, (int Serial, double Deadline)> active,
        int skill, double now, Func<int, bool, bool, int>? attackRejection = null)
    {
        int reason = TraitRejection(context, active, skill, now, attackRejection);
        if (reason != 0) return reason;
        return context.CastForbidden.TryGetValue(skill, out var forbidden)
            && forbidden.Any(group => active.TryGetValue(group, out var entry) && entry.Deadline > now) ? 0xDD : 0;
    }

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
        int Calc(int value, int maximum) => Percent ? (int)(float)((double)(float)value * maximum / 100) : (int)(float)value;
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

public sealed record AttributeStack(
    CombatEffectSpec First,
    IReadOnlyDictionary<int, CombatEffectSpec> Transitions,
    int Family,
    int Priority,
    IReadOnlyDictionary<int, CombatEffectSpec> OnExpiry)
{
    public static AttributeStack Read(TableManager manager, int group, Func<int, CombatEffectSpec> readLayer,
        bool timedEnd = false)
    {
        var root = StateGroupRow.Read(manager, group);
        var first = readLayer(group);
        var before = root.BeforeTransitions;
        var after = root.AfterTransitions;
        if (before.Length != after.Length || (before.Length != 0 && !root.IsStackableFlag))
            throw new InvalidOperationException($"invalid stack rule: {group}");

        var transitions = new Dictionary<int, CombatEffectSpec>();
        for (int index = 0; index < before.Length; index++)
        {
            if (!StateGroupRow.Read(manager, before[index]).IsStackableFlag
                || !transitions.TryAdd(before[index], readLayer(after[index])))
                throw new InvalidOperationException($"invalid stack rule: {group}/{before[index]}");
        }

        var onExpiry = new Dictionary<int, CombatEffectSpec>();
        if (timedEnd && root.Category == 4 && root.Family > 0)
        {
            foreach (var start in transitions.Values.Prepend(first))
            {
                var visited = new HashSet<int>();
                var current = start;
                while (true)
                {
                    if (!visited.Add(current.Group))
                        throw new InvalidOperationException($"cyclic expiry chain: {current.Group}");
                    var row = StateGroupRow.Read(manager, current.Group);
                    if (string.IsNullOrWhiteSpace(row.Row.Cells[16]) || row.Row.Cells[16] is "0" or "*") break;
                    int marker = row.Marker;
                    if (!onExpiry.TryGetValue(current.Group, out var successor))
                    {
                        successor = readLayer(marker);
                        if (successor.Family != root.Family || successor.DurationSeconds is not > 0
                            || successor.Category != current.Category || (transitions.Count != 0
                                && (!transitions.TryGetValue(successor.Group, out var upgrade) || upgrade.Group != current.Group)))
                            throw new InvalidOperationException($"invalid expiry successor: {current.Group}/{marker}");
                        onExpiry.Add(current.Group, successor);
                    }
                    current = successor;
                }
            }
        }
        return new AttributeStack(first, transitions, root.Family, ReadPriority(root), onExpiry);
    }

    private static int ReadPriority(StateGroupRow row) => string.IsNullOrWhiteSpace(row.Row.Cells[7])
        ? 0 : TableReader.ParseInt(row.Row.Cells[7]);

    public (CombatEffectSpec Effect, IReadOnlyList<int> Previous)? Select(TableManager manager,
        IEnumerable<KeyValuePair<int, (int Serial, double Deadline)>> active, double at)
    {
        var entries = active.ToArray();
        var live = entries.Where(entry => entry.Value.Deadline > at + CombatEffectMath.ContactEpsilon)
            .Select(entry => entry.Key).Order().ToArray();
        var expired = entries.Where(entry => entry.Value.Deadline <= at && Transitions.ContainsKey(entry.Key))
            .Select(entry => entry.Key).ToList();
        foreach (int group in live)
        {
            if (!Transitions.TryGetValue(group, out var layer)) continue;
            expired.Add(group);
            return (layer, expired);
        }

        if (Family != 0 && manager.Tables.TryGetValue(KnownTableIds.StateGroup, out var table))
        {
            foreach (int group in live)
            {
                if (!table.ByKey.TryGetValue(group, out var raw)) continue;
                var row = new StateGroupRow(raw);
                if (row.Family != Family) continue;
                if (ReadPriority(row) > Priority) return null;
                expired.Add(group);
                break;
            }
        }
        return (First, expired);
    }

    public bool Apply(CombatEffectContext context, IDictionary<int, (int Serial, double Deadline)> active,
        double at, Func<CombatEffectSpec, (int Serial, double Deadline)?> grant)
    {
        if (Select(context.Manager, active, at) is not { } choice || grant(choice.Effect) is not { } entry)
            return false;

        context.EffectsByGroup.TryAdd(choice.Effect.Group, choice.Effect);
        foreach (int previous in choice.Previous)
            if (previous != choice.Effect.Group) active.Remove(previous);
        active[choice.Effect.Group] = entry;
        return true;
    }

    public (CombatEffectSpec Effect, double Start, double Deadline)? Decay(int group, double deadline, double now)
    {
        if (now < deadline) return null;
        var visited = new HashSet<int>();
        while (OnExpiry.TryGetValue(group, out var successor))
        {
            if (!visited.Add(group) || successor.DurationSeconds is not int duration || duration <= 0)
                throw new InvalidOperationException($"invalid expiry chain: {group}");
            double start = deadline;
            deadline += duration;
            if (now < deadline) return (successor, start, deadline);
            group = successor.Group;
        }
        return null;
    }
}

public sealed record MethodDispels(int Frames, int? NextSlot, IReadOnlyList<StateDispel> Enter,
    IReadOnlyList<StateDispel> Finish, IReadOnlyList<StateDispel> Interrupt, IReadOnlyList<StateDispel> Decision)
{
    public static IReadOnlyList<StateDispel> OnHit(CombatEffectContext context, SkillMethod method,
        Func<string, int> resolveLimit, string recipient = "2") => method.Triggers(20006)
        .Where(trigger => trigger[1] == "2" && trigger[4] == recipient)
        .Select(trigger => StateDispel.Compile(context.Manager, trigger, resolveLimit(trigger[7])))
        .ToArray();

    public static IReadOnlyList<MethodDispels> Compile(CombatEffectContext context, SkillDefinition definition,
        Func<string, int> resolveLimit)
    {
        var methods = definition.Methods;
        var result = new MethodDispels[methods.Count];
        for (int slot = 0; slot < methods.Count; slot++)
        {
            var method = methods[slot];
            var enter = new List<StateDispel>();
            var finish = new List<StateDispel>();
            var interrupt = new List<StateDispel>();
            foreach (var trigger in method.Triggers(20006))
            {
                if (trigger[4] != "0") continue;
                var rules = trigger[1] switch
                {
                    "0" when Number(trigger[3]) == 0 => enter,
                    "4" => finish,
                    "5" => interrupt,
                    _ => null,
                };
                rules?.Add(StateDispel.Compile(context.Manager, trigger, resolveLimit(trigger[7])));
            }

            int? next = slot + 1 < methods.Count ? slot + 1 : null;
            var jumps = method.Triggers(10006);
            var jump = jumps.FirstOrDefault(trigger => trigger[1] == "4" && trigger[4] == "0");
            if (jump is not null)
            {
                int destination = Number(jump[7]);
                next = null;
                for (int candidate = 0; candidate < methods.Count; candidate++)
                {
                    if (methods[candidate].Key != destination) continue;
                    next = candidate;
                    break;
                }
            }

            bool decisionExit = jumps.Any(trigger => trigger[1] == "0" && trigger[4] == "1");
            result[slot] = new MethodDispels(method.Frames, next, enter, decisionExit ? [] : finish,
                interrupt, decisionExit ? finish : []);
        }

        if (!result.Any(method => method.Enter.Count + method.Finish.Count + method.Interrupt.Count + method.Decision.Count > 0))
            return [];
        for (int slot = 0; slot < result.Length; slot++)
            if (result[slot].NextSlot is int next && next <= slot)
                throw new InvalidOperationException("cyclic natural dispel route requires explicit method jumps");
        return result;
    }

    private static int Number(string value) => string.IsNullOrWhiteSpace(value) ? 0 : TableReader.ParseInt(value);
}

public sealed class DispelCursor(IReadOnlyList<MethodDispels> methods, double step)
{
    public int? Slot { get; private set; }
    public double Until { get; private set; }

    public void Enter(CombatEffectContext context, IDictionary<int, (int Serial, double Deadline)> active,
        int slot, double at)
    {
        var method = methods[slot];
        Slot = slot;
        Until = at + method.Frames * step;
        foreach (var rule in method.Enter) rule.Apply(context, active);
    }

    public void Advance(CombatEffectContext context, IDictionary<int, (int Serial, double Deadline)> active,
        double at, bool interrupted = false, bool handoff = false)
    {
        while (Slot is int slot)
        {
            var method = methods[slot];
            double boundary = Until + CombatEffectMath.ContactEpsilon;
            bool due = Until <= at + CombatEffectMath.ContactEpsilon;
            if (!due && !interrupted && !handoff) return;
            if (!due && interrupted)
            {
                foreach (var rule in method.Interrupt) rule.Apply(context, active);
                foreach (var rule in method.Decision) rule.Apply(context, active);
            }
            foreach (var rule in method.Finish) rule.Apply(context, active);
            Slot = null;
            if (!due || method.NextSlot is not int next || ((handoff || interrupted) && boundary >= at)) return;
            Enter(context, active, next, Until);
        }
    }
}

public sealed record LossTimerEntry(int Serial, double Deadline);

public sealed record LossTimerRenewal(int Group, int DurationSeconds, VitalLoss Pulse);

public sealed record LossTimer(VitalLoss? Loss, LossTimerEntry? Entry, double Due,
    AttributeStack? Successor = null, LossTimerRenewal? Renewal = null)
{
    public int IntervalSeconds => Loss?.IntervalSeconds ?? 0;
    public double Remaining(double at) => Math.Max(0, (Entry?.Deadline ?? Due) - at);

    public static LossTimer Start(VitalLoss? loss, LossTimerEntry entry, double at,
        AttributeStack? successor = null, LossTimerRenewal? renewal = null) =>
        new LossTimer(loss, entry, entry.Deadline, successor, renewal)
            .Schedule(loss is { IntervalSeconds: > 0 } ? at + loss.IntervalSeconds : entry.Deadline);

    public LossTimer Schedule(double at) => Entry is { } entry && (Successor is not null || Renewal is not null)
        && (Loss is null || at > entry.Deadline + CombatEffectMath.ContactEpsilon)
        ? this with { Due = entry.Deadline, Loss = null }
        : this with { Due = at };

    public bool Matches(LossTimerEntry? current) => Entry is null
        || (ReferenceEquals(Entry, current) && Due <= Entry.Deadline + CombatEffectMath.ContactEpsilon);

    public bool IsDue(LossTimerEntry? current, double now) => Matches(current)
        && Due <= now + CombatEffectMath.ContactEpsilon;

    public (VitalLoss? Pulse, LossTimer? Next, AttributeStack? Successor, LossTimerRenewal? Renewal) Advance()
    {
        bool expires = Entry is { } entry && Due >= entry.Deadline - CombatEffectMath.ContactEpsilon;
        if (expires && Successor is { } successor) return (null, null, successor, null);
        if (expires && Renewal is { } renewal) return (Loss, null, null, renewal);
        if (IntervalSeconds <= 0) return (Loss, null, null, null);

        var next = Schedule(Due + IntervalSeconds);
        return (Loss, next.Matches(Entry) ? next : null, null, null);
    }
}
