using System.Globalization;

namespace Server;

public sealed record EventScriptDescription(string? Raw, int? Id) { public int Column => 17; }
public sealed record EventScriptMethod(string Path, int Line, string? Raw, int? Value = null, string? Conversion = null)
{
    public int Column => 7;
}
public sealed record EventParticipation(string Status, EventScriptDescription Description,
    EventScriptMethod? Method = null, ushort? NotificationDescriptionId = null);
public sealed record EventScriptCell(string Path, int Line, int Column, string? Raw, string? TypeRaw);
public sealed record EventScriptRegistration(string Path, int Line, string? Module) { public int Column => 2; }
public sealed record EventScriptCallback(int Slot, string State, int? Column = null, string? Declaration = null,
    string? Selection = null, int? SelectedRegistration = null, IReadOnlyList<string>? CandidatePaths = null);
public sealed record EventScriptReference(int EventId, string Status, EventScriptCell? Event = null,
    EventParticipation? Participation = null, int? RegistrationId = null, EventScriptRegistration? Registration = null,
    EventScriptCallback? Callback = null)
{
    public IReadOnlyList<string> Sources { get; init; } = [];
}
public sealed record EventScriptReport(string Status, string Phase, IReadOnlyList<EventScriptReference> Events,
    IReadOnlyDictionary<string, int> Statuses, IReadOnlyDictionary<string, int> ParticipationStatuses)
{
    public string Scope => $"static_world_event_{(Phase == "join" ? "participation" : Phase)}_script_references";
}

public static partial class WorldEventScripts
{
    private static string? Cell(ScheduleRow row, int column) => row.Cells.ElementAtOrDefault(column);
    private static int? Integer(string? raw) => raw != null && !raw.Contains('\0') &&
        int.TryParse(raw.Trim(), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out int n) ? n : null;

    // String-backed numeric cells consume the leading decimal digits only.
    private static int? Prefix(string? raw, out string? conversion)
    {
        string token = (raw ?? "").Trim(' ', '\t', '\r', '\n', '\v', '\f');
        int start = token.StartsWith('+') || token.StartsWith('-') ? 1 : 0;
        int end = start;
        while (end < token.Length && char.IsAsciiDigit(token[end])) end++;
        if (end == start)
        {
            conversion = token.Length == 0 ? null : "no_decimal_prefix";
            return 0;
        }
        conversion = end == token.Length ? null : "decimal_prefix";
        return Integer(token[..end]);
    }

    private static EventParticipation Participation(ScheduleRow row, ScheduleTable? activities)
    {
        string? raw = Cell(row, 17);
        int? id = raw == "" ? 0 : Integer(raw);
        var description = new EventScriptDescription(raw, id);
        if (raw == null) return new("description_column_missing", description);
        if (id == null) return new("invalid_description_id", description);
        if (id == 0) return new("description_zero", description);
        if (activities?.HasMembers != true) return new("activity_table_unavailable", description);
        if (activities.KeyColumn != 1) return new("unexpected_activity_key_column", description);
        var matches = activities.ByKey[id.Value];
        if (!matches.Any()) return new("activity_missing", description);
        if (matches.Skip(1).Any()) return new("activity_ambiguous", description);
        var activity = matches.First();
        var method = new EventScriptMethod(activity.Path, activity.Line, Cell(activity, 7));
        if (method.Raw == null) return new("method_column_missing", description, method);
        if (activities.ColumnTypes.Count <= 7 || activities.ColumnTypes[7] != 0)
            return new("unexpected_method_type", description, method);
        int? value = Prefix(method.Raw, out var conversion);
        if (value == null) return new("invalid_method", description, method);
        return new(value switch { 0 => "notify", 1 => "script", _ => "other_method" }, description,
            method with { Value = value, Conversion = conversion }, value == 0 ? unchecked((ushort)id.Value) : null);
    }

    private static Dictionary<string, int> Counts(IEnumerable<string> statuses) =>
        statuses.GroupBy(s => s).ToDictionary(g => g.Key, g => g.Count());

    public static EventScriptReport Report(ScheduleTable? events, ScheduleTable? registrations = null,
        ScheduleTable? activities = null, IEnumerable<int>? eventIds = null, string phase = "join",
        IEnumerable<string>? sourcePaths = null, Func<string, int, EventScriptCallback>? callback = null)
    {
        int slot = phase switch
        {
            "join" => 37, "begin" => 34, "step" => 35, "end" => 36,
            _ => throw new ArgumentOutOfRangeException(nameof(phase), phase, "Unknown world-event script phase")
        };
        EventScriptReport Failure(string status) => new(status, phase, [], Counts([]), Counts([]));
        if (events?.HasMembers != true) return Failure("event_table_unavailable");
        if (registrations?.HasMembers == false) registrations = null;
        if (events.KeyColumn != 1 || registrations is { KeyColumn: not 0 }) return Failure("unexpected_key_column");

        var sources = (sourcePaths ?? []).Distinct(StringComparer.Ordinal).Order(StringComparer.Ordinal)
            .Select(path => (Path: path, Name: path[(path.LastIndexOf('/') + 1)..]))
            .Where(item => item.Name.Length > 2 && item.Name.EndsWith(".c", StringComparison.Ordinal))
            .ToLookup(item => item.Name[..^2], item => item.Path, StringComparer.Ordinal);
        var selected = eventIds?.ToArray();
        var rows = (selected is { Length: > 0 } ? selected : events.EventIds).Select(Reference).ToArray();
        return new("loaded", phase, rows, Counts(rows.Select(r => r.Status)),
            Counts(rows.Where(r => r.Participation != null).Select(r => r.Participation!.Status)));

        EventScriptReference Reference(int eventId)
        {
            var matches = events.ByKey[eventId];
            if (!matches.Any()) return new(eventId, "event_missing");
            if (matches.Skip(1).Any()) return new(eventId, "event_ambiguous");
            var row = matches.First();
            int column = phase == "join" ? 16 : 15;
            string? raw = Cell(row, column);
            string? typeRaw = phase == "join" ? null : Cell(row, 3);
            var cell = new EventScriptCell(row.Path, row.Line, column, raw, typeRaw);
            var participation = phase == "join" ? Participation(row, activities) : null;
            int? id = null;
            EventScriptRegistration? registration = null;
            EventScriptReference Result(string status) => new(eventId, status, cell, participation, id, registration);
            if (phase != "join")
            {
                if (typeRaw == null) return Result("event_type_missing");
                int? kind = Integer(typeRaw);
                if (kind == null) return Result("invalid_event_type");
                if (kind != 3) return Result("event_type_not_applicable");
            }
            if (raw == null) return Result("column_missing");
            if (raw == "") return Result("empty_reference");
            id = Integer(phase == "join" ? raw : raw.Split('*', 2)[0]);
            if (id == null) return Result("invalid_reference");
            if (phase == "join" && id == 0) return Result("zero_reference");
            if (registrations == null) return Result("registration_table_unavailable");
            var registered = registrations.ByKey[id.Value];
            if (!registered.Any()) return Result("registration_missing");
            if (registered.Skip(1).Any()) return Result("registration_ambiguous");
            var script = registered.First();
            string? module = Cell(script, 2);
            registration = new(script.Path, script.Line, module);
            if (string.IsNullOrEmpty(module) || module.Trim() != module || module.IndexOfAny(['/', '\\', '\0']) >= 0)
                return Result("invalid_module");
            var paths = sources[module].ToArray();
            var bound = callback == null ? new EventScriptCallback(slot, "metadata_unavailable") :
                module.Any(c => c > 127) ? new EventScriptCallback(slot, "unsupported_connection_key") : callback(module, slot);
            return Result(paths.Length switch { 0 => "source_missing", 1 => "source_found", _ => "source_ambiguous" })
                with { Sources = paths, Callback = bound };
        }
    }
}
