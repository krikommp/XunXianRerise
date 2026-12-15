using System.Text.RegularExpressions;

namespace Server;

public sealed record NoticeCandidate(int Ordinal, string Raw, int? Id, int? ClientTextKey, string RequestState);
public sealed record NoticeField(int Column, string? Raw, string State, IReadOnlyList<NoticeCandidate> Candidates);
public sealed record NoticeTarget(int? Id, string State, int? SceneId = null, int? SignedRoute = null,
    string? OwnerScenesRaw = null, string? AreaPath = null, int? AreaLine = null);
public sealed record NoticeScope(string? Raw, string State, int? Mode, IReadOnlyList<int?> Arguments,
    IReadOnlyList<NoticeTarget> Targets)
{
    public int Column => 13;
}
public sealed record NoticeEvent(int EventId, string Path, int Line, string? EnabledRaw, string? TypeRaw,
    string? ScriptParametersRaw, NoticeScope ScopeField, IReadOnlyDictionary<string, NoticeField> Notices);
public sealed record NoticeTextEntry(string State, string? Path = null, int? Line = null, string? TextRaw = null,
    string? TextRead = null, IReadOnlyDictionary<string, string?>? DisplayColumnsRaw = null);
public sealed record NoticeTextIndex(string Status, IReadOnlyList<string> Members, int? Column,
    IReadOnlyDictionary<int, NoticeTextEntry> Entries);
public sealed record EventNoticeIndex(string Status, IReadOnlyList<string> EventTable, IReadOnlyList<NoticeEvent> Events,
    int? TotalEventRecords = null, IReadOnlyDictionary<string, IReadOnlyDictionary<int, int>>? CandidateCountDistribution = null,
    NoticeTextIndex? ClientText = null)
{
    public string Scope => "offline_world_event_notice_inputs";
}

// Offline projection only. No candidate selection, scene lookup or message dispatch.
public static class WorldEventNotices
{
    private static readonly (string Phase, int Column)[] Phases = [("begin", 10), ("step", 12), ("end", 11)];
    private static readonly Regex DecimalPrefix = new(@"\A[ \t\r\n\v\f]*([+-]?[0-9]+)");

    private static int? Integer(string? raw)
    {
        var match = DecimalPrefix.Match(raw ?? "");
        return match.Success ? KeyIndex.Decimal(match.Groups[1].Value) : 0;
    }

    private static string? Cell(ScheduleRow row, int column) => row.Cells.ElementAtOrDefault(column);

    // ScheduleTable exposes member presence and row paths, but no separate member list.
    private static string[] Members(ScheduleTable? table) => table is { HasMembers: true }
        ? table.OrderedRows.Select(row => row.Path).Distinct().ToArray() : [];

    private static NoticeTarget Target(int mode, int? id, ScheduleTable? areas)
    {
        if (id is not int value) return new(null, "unverified_integer_range");
        if (mode == 1) return new(id, "scene_lookup_required", SceneId: value);
        if (mode == 2) return new(id, "host_route", SignedRoute: unchecked((short)value));
        if (areas is not { HasMembers: true }) return new(id, "area_table_unavailable");
        if (areas.KeyColumn != 1 || areas.ColumnTypes.ElementAtOrDefault(16) != 4)
            return new(id, "unexpected_area_table_schema");
        var rows = areas.ByKey[value];
        if (!rows.Any()) return new(id, "area_missing");
        if (rows.Count() > 1) return new(id, "area_ambiguous");
        var area = rows.Single();
        var owners = Cell(area, 16);
        return new(id, "scene_area_lookup_required", Integer(owners), OwnerScenesRaw: owners,
            AreaPath: area.Path, AreaLine: area.Line);
    }

    private static NoticeScope DecodeScope(string? raw, ScheduleTable? areas)
    {
        if (string.IsNullOrEmpty(raw)) return new(raw, raw == null ? "missing_column" : "empty", null, [], []);
        var parts = raw.Split('*');
        var mode = Integer(parts[0]);
        var arguments = parts.Skip(1).Select(Integer).ToArray();
        string state = mode switch
        {
            0 => "default_broadcast", 1 => "scene_instances", 2 => "host_routes", 3 => "scene_areas",
            _ => "unsupported_mode"
        };
        return new(raw, state, mode, arguments, mode is 1 or 2 or 3
            ? arguments.Select(id => Target(mode.Value, id, areas)).ToArray() : []);
    }

    private static NoticeField DecodeField(int column, string? raw, int? mode)
    {
        if (string.IsNullOrEmpty(raw)) return new(column, raw, raw == null ? "missing_column" : "empty", []);
        var candidates = raw.Split('*').Select((text, ordinal) =>
        {
            var value = Integer(text);
            string request = value switch
            {
                null => "unverified_integer_range",
                <= 0 => "nonpositive_id",
                _ => mode is >= 0 and <= 3 ? "configured_scope" : "scope_unavailable"
            };
            return new NoticeCandidate(ordinal, text, value, value > 0 ? value & 0xffff : null, request);
        }).ToArray();
        return new(column, raw, "configured", candidates);
    }

    private static NoticeTextIndex TextIndex(ScheduleTable table, IEnumerable<NoticeEvent> events)
    {
        var entries = new Dictionary<int, NoticeTextEntry>();
        if (!table.HasMembers) return new("table_unavailable", [], null, entries);
        var members = Members(table);
        if (table.KeyColumn != 0) return new("unexpected_table_schema", members, 1, entries);
        var keys = events.SelectMany(e => e.Notices.Values).SelectMany(field => field.Candidates)
            .Select(candidate => candidate.ClientTextKey).OfType<int>().Distinct().Order();
        foreach (int key in keys)
        {
            var rows = table.ByKey[key];
            if (!rows.Any()) entries[key] = new("missing");
            else if (rows.Count() > 1) entries[key] = new("ambiguous");
            else
            {
                var row = rows.Single();
                var text = Cell(row, 1);
                entries[key] = new(text == null ? "missing_column" : "resolved", row.Path, row.Line, text, text ?? "",
                    new Dictionary<string, string?> { ["2"] = Cell(row, 2), ["3"] = Cell(row, 3) });
            }
        }
        return new("loaded", members, 1, entries);
    }

    public static EventNoticeIndex Index(ScheduleTable? events, IEnumerable<int>? eventIds = null,
        ScheduleTable? areas = null, ScheduleTable? clientText = null)
    {
        if (events is not { HasMembers: true }) return new("event_table_unavailable", [], []);
        var members = Members(events);
        if (events.KeyColumn != 1 || events.ColumnTypes.ElementAtOrDefault(13) != 4 ||
            Phases.Any(p => events.ColumnTypes.ElementAtOrDefault(p.Column) != 4))
            return new("unexpected_table_schema", members, []);

        var selected = eventIds?.ToHashSet();
        var result = new List<NoticeEvent>();
        foreach (var row in events.OrderedRows)
        {
            var kind = Cell(row, 3);
            if (Integer(kind) != 3 || (selected is { Count: > 0 } && !selected.Contains(row.EventId))) continue;
            var scope = DecodeScope(Cell(row, 13), areas);
            var notices = Phases.ToDictionary(p => p.Phase, p => DecodeField(p.Column, Cell(row, p.Column), scope.Mode));
            result.Add(new(row.EventId, row.Path, row.Line, Cell(row, 2), kind, Cell(row, 15), scope, notices));
        }
        var counts = new Dictionary<string, IReadOnlyDictionary<int, int>>();
        foreach (var (phase, _) in Phases)
            counts[phase] = result.GroupBy(e => e.Notices[phase].Candidates.Count).ToDictionary(g => g.Key, g => g.Count());
        return new("loaded", members, result, events.OrderedRows.Count, counts,
            clientText == null ? null : TextIndex(clientText, result));
    }
}
