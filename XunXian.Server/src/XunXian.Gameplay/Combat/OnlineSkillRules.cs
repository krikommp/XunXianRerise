using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace Server;

public abstract record CastEffect(double At);
public sealed record CastSpend(double At, int Attribute, int Amount) : CastEffect(At);
public sealed record CastRage(double At, int Amount) : CastEffect(At);
public sealed record CastState(double At, ushort Group, int Duration, int Interval, int Rage) : CastEffect(At);
public sealed record CastContact(double At, float Reach, uint Flat, ushort Percent, float TravelPerStep = 0, int Arc = 180) : CastEffect(At);
public sealed record CastSummon(double At) : CastEffect(At);

public sealed record CastProgram(ushort CooldownGroup, int Cooldown, int WeaponFlags, float Reach, bool AutoApproach,
    double Duration, IReadOnlyList<CastEffect> Effects)
{
    public bool RequiresTarget => Effects.Any(effect => effect is CastContact);
}

public sealed class TimedSkillCast(CastProgram program, double start)
{
    private int index;

    public double Duration => program.Duration;

    public bool Advance(double now, Func<CastEffect, bool> apply)
    {
        double elapsed = now - start;
        while (index < program.Effects.Count && program.Effects[index].At <= elapsed)
        {
            if (!apply(program.Effects[index])) return true;
            index++;
        }
        return elapsed >= program.Duration && index == program.Effects.Count;
    }
}

public interface IOnlineSkillRules
{
    CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool targetDown, Func<int, int> draw, bool npc = false);
    float ActorRadius(int template);
    float GroundSpeed(int template, int column);
    bool HasWeapons(byte[] save, int flags);
    int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target);
    int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target, IEnumerable<ushort> activeGroups);
    RecoveryRules Recovery { get; }
}

public sealed class OnlineSkillRules(ResourceCatalog catalog, TableManager tables) : IOnlineSkillRules
{
    // native_gateway_server.py MELEE_BASICS, only used for continuous input.
    public static bool IsMeleeBasic(int id) => id is 2001 or 3001;
    private readonly SkillCatalog skills = new(tables);
    private readonly SceneRules stats = new(catalog);
    private readonly NpcDefinitions npcs = new(catalog);
    private readonly float metres = WorldDefines.MetresPerYard(catalog);

    public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool targetDown, Func<int, int> draw, bool npc = false)
    {
        const double step = WorldClock.StepMs / 1000.0;
        int table = SkillCatalog.GroupTables.SingleOrDefault(group =>
            tables.Tables.TryGetValue(group, out var rows) && rows.ByKey.ContainsKey(id));
        if (table == 0) throw new InvalidDataException("skill has no method group");
        var definition = skills.GetDefinition(table, id);
        if (definition.Methods.Count == 0) throw new InvalidDataException("skill has no methods");
        var effects = new List<CastEffect>();
        var visited = new HashSet<int>();
        double elapsed = 0;
        int slot = 0;
        float reach = Number(definition.Methods[0].Row, 10) * metres;

        while (slot < definition.Methods.Count)
        {
            if (!visited.Add(slot)) throw new InvalidDataException("cyclic skill method path");
            var method = definition.Methods[slot];
            double end = elapsed + method.Frames * step;
            foreach (var (column, attribute, rankColumn) in new[] { (39, 8, 11), (40, 9, 12), (50, 25, 0) })
            {
                int cost = RankValue(id, rank, Number(method.Row, column), rankColumn);
                if (cost < 0) throw new InvalidDataException("unsupported resource formula");
                if (cost > 0) effects.Add(new CastSpend(end, attribute, cost));
            }

            int next = slot + 1;
            foreach (var trigger in method.Events)
            {
                int code = Number(trigger, 2), mode = Number(trigger, 4);
                int phase = Number(trigger, 1);
                double at = (phase == 4 ? end : elapsed) + Number(trigger, 3) * step;
                switch (code)
                {
                    case >= 30000 and < 40000:
                    case 20013: // Resource checkpoint, with the actual amounts in the method columns.
                        break;
                    case 20010 when mode == 1 && Number(trigger, 6) == 1:
                        effects.Add(new CastRage(at, Number(trigger, 5)));
                        break;
                    case 10001 when mode == 3 && Number(method.Row, 20) == 100:
                        effects.Add(State(at, RankValue(id, rank, Number(method.Row, 19), 15)));
                        break;
                    case 10001 when mode == 0 && Number(trigger, 6) == 0 && (npc || Number(trigger, 7) == 180) &&
                        Number(method.Row, 33) == 0 && Number(method.Row, 34) == 0 && Number(method.Row, 19) == 0:
                        effects.Add(new CastContact(at, Number(trigger, 5) * metres,
                            checked((uint)RankValue(id, rank, Number(method.Row, 31), 7)),
                            checked((ushort)TalentValue(Number(method.Row, 32), 15)), Arc: Number(trigger, 7)));
                        break;
                    case 20018 when Number(method.Row, 33) == 0 && Number(method.Row, 34) == 0:
                        var unit = MethodUnitRow.Resolve(tables, mode);
                        var bank = tables.Table(unit.TriggerBankTableId);
                        var travel = unit.EventIds.Select(key => bank.Row(key).Cells).Single(row => Number(row, 2) == 20017);
                        float speed = Number(travel, 4) / 10000f;
                        effects.Add(new CastContact(at + Number(travel, 3) * step, 0,
                            checked((uint)RankValue(id, rank, Number(method.Row, 31), 7)),
                            checked((ushort)TalentValue(Number(method.Row, 32), 15)), speed > 0 ? speed : .01f));
                        break;
                    case 10006 when mode is 0 or 1 or 5 or 7 or 8:
                        bool jump = mode switch
                        {
                            0 => true,
                            1 => states.Contains(Number(trigger, 5)),
                            5 => targetDown,
                            7 => false, // Deferred end-of-action input, handled by the next cast request.
                            _ => draw(100) < Number(trigger, 5),
                        };
                        if (jump)
                        {
                            int methodKey = Number(trigger, 7);
                            next = Enumerable.Range(0, definition.Methods.Count).Single(i => definition.Methods[i].Key == methodKey);
                        }
                        break;
                    default:
                        // Unsupported branch selectors and auxiliary client-only events do not
                        // invalidate the supported resource, state, and contact effects.
                        break;
                }
            }
            elapsed = end;
            // The contact stage completes the action. Repeating/combining stages is a separate input path.
            if (effects.Any(effect => effect is CastContact { TravelPerStep: 0 })) break;
            slot = next;
        }
        if (effects.Count == 0 || effects.All(effect => effect is CastSpend))
            throw new InvalidDataException("skill has no supported effect");
        return new(checked((ushort)Number(definition.Group, 20)), Number(definition.Group, 21), Number(definition.Group, 10),
            reach, (Number(definition.Group, 5) & 2) != 0, Math.Max(elapsed, effects.Max(effect => effect.At)),
            effects.OrderBy(effect => effect.At).ToArray());
    }

    public RecoveryRules Recovery => stats.Recovery;

    public float ActorRadius(int template) => npcs.Radius(template);

    public float GroundSpeed(int template, int column)
    {
        var npc = npcs.Resolve(template) ?? throw new InvalidDataException("missing character appearance");
        var value = catalog.Lookup(83, npc.Appearance, column).Text ?? throw new InvalidDataException("missing movement speed");
        return TableReader.ParseFloat(value) / 1000;
    }

    private int TalentValue(int value, int column)
    {
        if (value >= 0) return value;
        int key = -value % 100000 - 10000;
        if (key <= 0 || key >= 10000) throw new InvalidDataException("unsupported talent reference");
        return TableReader.ParseInt(tables.Table(206).Row(key).Cells[column].Split('*')[0]);
    }
    public bool HasWeapons(byte[] save, int flags)
    {
        if ((flags & 3072) == 0) return true;
        var items = SavedInventory.Read(save).Units.Values;
        return ((flags & 1024) == 0 || items.Any(item => item.Position == 1810 && EquipmentRuntime.HasWear(item))) &&
            ((flags & 2048) == 0 || items.Any(item => item.Position == 1811));
    }

    public int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target)
    {
        var factor = stats.DamageFactors(level);
        return SkillDamage.Calculate(new Strike(false, hit.Flat, hit.Percent, 100),
            new AttackStats(checked((ushort)level), checked((uint)power), 0, factor.Physical, factor.Spell), PlayerDefense(target));
    }

    public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target, IEnumerable<ushort> activeGroups)
    {
        var defense = template is int npc ? npcs.Defenses(npc) : PlayerDefense(target);
        int penetration = activeGroups.Distinct().Sum(group => FlatStateModifier(group, 45));
        defense.Item1 = (uint)Math.Clamp((long)defense.Item1 - penetration, 0, uint.MaxValue);
        // The first contact implementation uses the ordinary, noncritical calculation.
        return SkillDamage.Calculate(new Strike(false, hit.Flat, hit.Percent, 100), AttackStats.Read(source, stats), defense);
    }

    private (uint, uint) PlayerDefense(byte[]? target)
    {
        if (target == null) throw new InvalidDataException("target has no saved attributes");
        var attributes = SaveDocument.Parse(target).Cells(10);
        var equipment = EquipmentRuntime.FlatEquipmentAttributes(stats.Row, target);
        int toughness = checked(attributes.GetValueOrDefault(6) + equipment[3]);
        return ((uint)Math.Max(0, checked(2 * toughness + equipment[15])), (uint)Math.Max(0, checked(4 * toughness)));
    }

    private int FlatStateModifier(ushort group, int attribute)
    {
        var cells = StateData(group);
        var values = TableReader.ParseIntArray(cells[8]);
        int modifier = 0;
        for (int i = 0; i + 2 < values.Length; i += 3)
            if (values[i] == 0 && values[i + 1] == attribute) modifier += values[i + 2];
        return modifier;
    }

    private string[] StateData(int group)
    {
        var state = tables.Table(205).Row(group).Cells;
        int effectId = TableReader.ParseInt(state[3].Split('*')[0]);
        return tables.Table(204).Row(effectId).Cells;
    }

    private CastState State(double at, int group)
    {
        var data = StateData(group);
        int duration = Number(data, 2), interval = Number(data, 10), rage = Number(data, 15);
        if (duration <= 0 || (rage != 0 && interval <= 0)) throw new InvalidDataException("unsupported state duration");
        return new(at, checked((ushort)group), duration, interval, rage);
    }

    private int RankValue(int id, int rank, int value, int column) => value == -20001 && column != 0
        ? Number(tables.Table(209).Row(id).Cells, checked(column + 13 * (rank - 1))) : value;

    private static int Number(string[] row, int column) => column >= row.Length || string.IsNullOrWhiteSpace(row[column])
        ? 0 : TableReader.ParseInt(row[column]);
}
