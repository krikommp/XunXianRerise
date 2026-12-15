using System.Text.RegularExpressions;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

public sealed partial class SkillCatalog
{
    public static readonly IReadOnlyList<int> GroupTables = [195, 196, 197, 200, 201, 202];

    private readonly TableManager manager;
    private readonly bool shadow;
    private readonly Dictionary<(int Table, int Skill), SkillDefinition> definitions = [];

    public SkillCatalog(TableManager manager, bool shadow = false)
    {
        this.manager = manager;
        this.shadow = shadow;
    }

    public SkillDefinition this[int table, int skill] => GetDefinition(table, skill);

    public SkillDefinition GetDefinition(int table, int skill)
    {
        if (definitions.TryGetValue((table, skill), out var cached))
            return cached;

        var group = manager.Table(table).Row(skill).Cells;
        var methodIds = ParseIntArray(group[2]);
        var methods = new SkillMethod[methodIds.Length];
        for (int i = 0; i < methodIds.Length; i++)
        {
            int mid = methodIds[i];
            var mRow = manager.Table(table + 1).Row(mid).Cells;
            var eventIds = string.IsNullOrWhiteSpace(mRow[2]) ? [] : ParseIntArray(mRow[2]);
            var events = new string[eventIds.Length][];
            for (int j = 0; j < eventIds.Length; j++)
            {
                events[j] = manager.Table(table + 2).Row(eventIds[j]).Cells;
            }
            var method = new SkillMethod(mid, mRow, events).BindEntrySource();
            methods[i] = method;
        }

        var def = new SkillDefinition(table, skill, group, methods);
        definitions[(table, skill)] = def;
        return def;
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

    private static int[] ParseIntArray(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return [];
        var val = TableReader.TypedValue(raw, 4);
        if (val is int[] ints) return ints;
        if (val is object?[] objs) return objs.Select(o => Convert.ToInt32(o)).ToArray();
        return [];
    }

    [GeneratedRegex(@"^\s*([+-]?[0-9]+)")]
    private static partial Regex LeadingSignedIntRegex();
}
