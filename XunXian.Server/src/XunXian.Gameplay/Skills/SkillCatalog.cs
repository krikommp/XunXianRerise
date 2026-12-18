using System.Collections.Concurrent;
using System.Collections.Immutable;
using System.Text.RegularExpressions;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

public sealed partial class SkillCatalog
{
    public static readonly IReadOnlyList<int> GroupTables = [181, 184, 187, 190, 193, 196, 214, 217, 220, 1362, 1365];

    private readonly TableManager manager;
    private readonly bool shadow;
    private readonly SkillCompiler compiler;
    private readonly ConcurrentDictionary<(int Table, int Skill), SkillDefinition> definitions = new();

    public SkillCatalog(TableManager manager, bool shadow = false)
    {
        this.manager = manager;
        this.shadow = shadow;
        compiler = new SkillCompiler(manager, this);
    }

    public CompiledSkill Compile(int table, int skillId, int rank) => compiler.Compile(table, skillId, rank);

    public ImmutableDictionary<SkillKey, CompiledSkill> CompileRanks(IEnumerable<SkillKey> keys, float metresPerYard) =>
        compiler.CompileRanks(keys, metresPerYard);

    public SkillDefinition this[int table, int skill] => GetDefinition(table, skill);

    public bool TryGetDefinition(int table, int skill, out SkillDefinition? definition)
    {
        if (definitions.TryGetValue((table, skill), out definition))
            return true;
        try
        {
            definition = GetDefinition(table, skill);
            return true;
        }
        catch (KeyNotFoundException)
        {
            definition = null;
            return false;
        }
    }

    public SkillDefinition GetDefinition(int table, int skill)
    {
        if (definitions.TryGetValue((table, skill), out var cached))
            return cached;

        var groupRow = SkillGroupRow.Read(manager, table, skill);
        var methodIds = groupRow.MethodIds;
        var methods = new SkillMethod[methodIds.Length];
        for (int i = 0; i < methodIds.Length; i++)
        {
            int mid = methodIds[i];
            var mRow = manager.Table(table + 1).Row(mid).Cells;
            var eventIds = TableReader.ParseIntArray(mRow[2]);
            var events = new string[eventIds.Length][];
            for (int j = 0; j < eventIds.Length; j++)
            {
                events[j] = manager.Table(table + 2).Row(eventIds[j]).Cells;
            }
            var method = new SkillMethod(mid, mRow, events).BindEntrySource();
            methods[i] = method;
        }

        var def = new SkillDefinition(table, skill, groupRow.Row.Cells, methods);
        return definitions.GetOrAdd((table, skill), def);
    }

    public SkillCatalog WithDefinition(SkillDefinition definition)
    {
        var copy = new SkillCatalog(manager, shadow);
        copy.definitions[(definition.Table, definition.Key)] = definition;
        return copy;
    }

    public static int HitArc(string[] ev) =>
        ev[4] == "2" ? 180 : TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[7]) ? "0" : ev[7]);

    public static int HitRotation(string[] ev)
    {
        int rot = TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[6]) ? "0" : ev[6]);
        if (rot is < 0 or >= 360) throw new InvalidOperationException($"unsupported hit rotation: {ev[0]}");
        return rot;
    }

    public static float ScopeVerticalLimit(string[] trigger, float metresPerYard)
    {
        if (trigger[2] != "10001" || trigger[4] != "1")
            throw new InvalidOperationException("expected type 1 scope");
        string text = trigger.Length > 8 ? trigger[8] : "";
        var match = LeadingSignedIntRegex().Match(text);
        int height = match.Success ? int.Parse(match.Groups[1].Value) : 0;
        return (height == 0 ? 3 : height) * 0.5f * metresPerYard;
    }

    public static int FirstPacketSeed(int entry, int? previous, bool fresh)
    {
        if (fresh || !previous.HasValue) return entry;
        return previous.Value;
    }

    public ContactAction Contact(int table, int skill, float metresPerYard, int? slot = null)
    {
        var def = GetDefinition(table, skill);
        int resolved = def.ResolveSlot(slot);
        var method = def.Methods[resolved];
        var hits = method.Triggers(10001);
        if (hits.Count == 0)
            throw new UnsupportedDirectHitException($"skill {skill} slot {resolved} has no direct hit trigger");
        var releaseFrames = hits.Select(h => TableReader.ParseInt(string.IsNullOrWhiteSpace(h[3]) ? "0" : h[3])).ToArray();
        var timing = new SkillTiming(method.Frames, releaseFrames);
        return new ContactAction(skill, resolved, method, timing, def.RangeYards * metresPerYard);
    }

    public AreaAction Area(int table, int skill, float metresPerYard, int? slot = null, bool npcControl = false)
    {
        var def = GetDefinition(table, skill);
        int resolved = def.ResolveSlot(slot);
        var method = def.Methods[resolved];
        var hits = method.Triggers(10001);
        if (hits.Count == 0)
            throw new UnsupportedAreaEventException($"skill {skill} slot {resolved} has no area event");
        var areaEvents = new AreaEvent[hits.Count];
        var releaseFrames = new int[hits.Count];
        for (int i = 0; i < hits.Count; i++)
        {
            var ev = hits[i];
            int frame = TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[3]) ? "0" : ev[3]);
            releaseFrames[i] = frame;
            areaEvents[i] = new AreaEvent(
                TableReader.ParseInt(ev[0]),
                TableReader.ParseInt(ev[1]),
                TableReader.ParseInt(ev[2]),
                frame,
                TableReader.ParseInt(ev[4]),
                TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[5]) ? "0" : ev[5]) * metresPerYard,
                HitArc(ev),
                TableReader.ParseInt(string.IsNullOrWhiteSpace(method.Row[11]) ? "1" : method.Row[11]),
                HitRotation(ev),
                npcControl && ev[4] == "1" && ev.Length > 11 && ev[11] == "1");
        }
        return new AreaAction(skill, resolved, method, new SkillTiming(method.Frames, releaseFrames), areaEvents);
    }

    public static Dictionary<string, Dictionary<int, bool>> IntervalSwitches(string[][] events, int lifetime, string kind)
    {
        var targets = new Dictionary<string, (string Phase, string Kind)>();
        foreach (var e in events)
        {
            int k = TableReader.ParseInt(e[2]);
            if (k is < 30000 or >= 40000)
                targets[e[0]] = (e[1], e[2]);
        }

        var switches = new Dictionary<string, Dictionary<int, bool>>();
        foreach (var ev in events)
        {
            if (ev[2] != "10005") continue;
            if (!targets.TryGetValue(ev[4], out var target)) continue;
            if (ev[1] != "0" || target != ("1", kind) || ev[5] is not ("" or "0" or "1"))
                throw new InvalidOperationException($"unsupported trigger switch {ev[0]}");
            int frame = SkillMotionMath.TriggerFrames(0, TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[3]) ? "0" : ev[3]), lifetime)[0];
            if (!switches.TryGetValue(ev[4], out var map))
            {
                map = [];
                switches[ev[4]] = map;
            }
            map[frame] = ev[5] == "1";
        }
        return switches;
    }

    public static IEnumerable<int> EnabledFrames(string[] ev, int lifetime, IReadOnlyDictionary<string, Dictionary<int, bool>> switches)
    {
        switches.TryGetValue(ev[0], out var gates);
        var frames = SkillMotionMath.TriggerFrames(
            TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[1]) ? "0" : ev[1]),
            TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[3]) ? "0" : ev[3]),
            lifetime);
        foreach (int frame in frames)
        {
            bool disabled = false;
            if (gates != null)
            {
                int? last = null;
                foreach (int at in gates.Keys)
                {
                    if (at <= frame && (!last.HasValue || at > last.Value)) last = at;
                }
                if (last.HasValue) disabled = gates[last.Value];
            }
            if (!disabled) yield return frame;
        }
    }

    public static IReadOnlyList<(int Group, int Chance, int Source)> HitStateSlots(SkillMethod method)
    {
        var list = new List<(int, int, int)>();
        for (int offset = 19; offset + 2 < Math.Min(31, method.Row.Length); offset += 3)
        {
            int group = TableReader.ParseInt(string.IsNullOrWhiteSpace(method.Row[offset]) ? "0" : method.Row[offset]);
            int chance = TableReader.ParseInt(string.IsNullOrWhiteSpace(method.Row[offset + 1]) ? "0" : method.Row[offset + 1]);
            int source = TableReader.ParseInt(string.IsNullOrWhiteSpace(method.Row[offset + 2]) ? "0" : method.Row[offset + 2]);
            if (group != 0 || chance != 0 || source != 0)
                list.Add((group, chance, source));
        }
        return list;
    }

    public bool HasDelayedServerRelease(int table, int skill, int? slot = null)
    {
        var def = GetDefinition(table, skill);
        int resolved = def.ResolveSlot(slot);
        var method = def.Methods[resolved];
        foreach (var ev in method.Triggers(20018))
        {
            var unit = MethodUnitRow.Resolve(manager, TableReader.ParseInt(ev[4]));
            if (unit.EventIds.Length == 0) throw new InvalidOperationException($"empty server unit: {unit.UnitId}");
            var bank = manager.Table(unit.TriggerBankTableId);
            if (unit.EventIds.Any(k => bank.Row(k).Cells[2] == "20017"))
                return true;
        }
        return false;
    }

    [GeneratedRegex(@"^\s*([+-]?[0-9]+)")]
    private static partial Regex LeadingSignedIntRegex();
}
