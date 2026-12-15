using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace Server;

public abstract record CastEffect(double At);
public sealed record CastSpend(double At, int Attribute, int Amount) : CastEffect(At);
public sealed record CastRage(double At, int Amount) : CastEffect(At);
public sealed record CastState(double At, ushort Group, int Duration, int Interval, int Rage) : CastEffect(At);
public sealed record CastContact(double At, float Reach, uint Flat, ushort Percent) : CastEffect(At);

public sealed record CastProgram(ushort CooldownGroup, int Cooldown, int WeaponFlags, float Reach,
    double Duration, IReadOnlyList<CastEffect> Effects)
{
    public bool RequiresTarget => Effects.Any(effect => effect is CastContact);
}

public sealed class TimedSkillCast(CastProgram program, double start)
{
    private int index;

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

public sealed class OnlineSkillRules(ResourceCatalog catalog, TableManager tables)
{
    private readonly SkillCatalog skills = new(tables);
    private readonly SceneRules stats = new(catalog);
    private readonly NpcDefinitions npcs = new(catalog);
    private readonly float metres = WorldDefines.MetresPerYard(catalog);

    public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool targetDown, Func<int, int> draw)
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
                        effects.Add(State(at, Number(method.Row, 19)));
                        break;
                    case 10001 when mode == 0 && Number(trigger, 6) == 0 && Number(trigger, 7) == 180 &&
                        Number(method.Row, 33) == 0 && Number(method.Row, 34) == 0 && Number(method.Row, 19) == 0:
                        effects.Add(new CastContact(at, Number(trigger, 5) * metres,
                            checked((uint)RankValue(id, rank, Number(method.Row, 31), 7)), checked((ushort)Number(method.Row, 32))));
                        break;
                    case 10006 when mode is 1 or 5 or 8:
                        bool jump = mode switch
                        {
                            1 => states.Contains(Number(trigger, 5)),
                            5 => targetDown,
                            _ => draw(100) < Number(trigger, 5),
                        };
                        if (jump)
                        {
                            int methodKey = Number(trigger, 7);
                            next = Enumerable.Range(0, definition.Methods.Count).Single(i => definition.Methods[i].Key == methodKey);
                        }
                        break;
                    default:
                        throw new InvalidDataException($"unsupported skill trigger {code}/{mode}");
                }
            }
            elapsed = end;
            // The contact stage completes the action. Repeating/combining stages is a separate input path.
            if (effects.Any(effect => effect is CastContact)) break;
            slot = next;
        }
        if (effects.Count == 0 || effects.All(effect => effect is CastSpend))
            throw new InvalidDataException("skill has no supported effect");
        return new(checked((ushort)Number(definition.Group, 20)), Number(definition.Group, 21), Number(definition.Group, 10),
            reach, Math.Max(elapsed, effects.Max(effect => effect.At)), effects.OrderBy(effect => effect.At).ToArray());
    }

    public RecoveryRules Recovery => stats.Recovery;

    public float ActorRadius(int template) => npcs.Radius(template);
    public bool HasWeapons(byte[] save, int flags)
    {
        if ((flags & 3072) == 0) return true;
        var items = SavedInventory.Read(save).Units.Values;
        return ((flags & 1024) == 0 || items.Any(item => item.Position == 1810 && EquipmentRuntime.HasWear(item))) &&
            ((flags & 2048) == 0 || items.Any(item => item.Position == 1811));
    }

    public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target)
    {
        var defense = template is int npc ? npcs.Defenses(npc) : PlayerDefense(target);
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

    private CastState State(double at, int group)
    {
        var state = tables.Table(205).Row(group).Cells;
        var data = tables.Table(204).Row(Number(state, 3)).Cells;
        int duration = Number(data, 2), interval = Number(data, 10), rage = Number(data, 15);
        if (duration <= 0 || (rage != 0 && interval <= 0)) throw new InvalidDataException("unsupported state duration");
        return new(at, checked((ushort)group), duration, interval, rage);
    }

    private int RankValue(int id, int rank, int value, int column) => value == -20001 && column != 0
        ? Number(tables.Table(209).Row(id).Cells, checked(column + 13 * (rank - 1))) : value;

    private static int Number(string[] row, int column) => column >= row.Length || string.IsNullOrWhiteSpace(row[column])
        ? 0 : TableReader.ParseInt(row[column]);
}
