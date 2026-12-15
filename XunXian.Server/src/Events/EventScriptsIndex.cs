namespace Server;

public sealed record EventStepInterval(string? Raw, int? Minutes, string Kind, long? IntervalSeconds);
public sealed record EventPhaseRow(int EventId, string Path, int Line, string? EnabledRaw, string? TypeRaw,
    string? ParametersRaw, string? FirstToken, int? RegistrationId, string ReferenceStatus, EventStepInterval? StepInterval)
{
    public int[]? CallbackArguments => RegistrationId.HasValue ? [EventId] : null;
}
public sealed record EventPhaseRegistration(string State, IReadOnlyList<EventScriptRegistration> NumericRows,
    int? SelectedNumericRow, string Module, IReadOnlyDictionary<string, EventScriptCallback> Connections);
public sealed record EventPhaseIndex(string Status, IReadOnlyList<EventPhaseRow> Events,
    IReadOnlyDictionary<int, EventPhaseRegistration> Registrations, int TotalEventRecords,
    IReadOnlyDictionary<string, int> ReferenceStatuses);

public static partial class WorldEventScripts
{
    public static EventPhaseIndex PhaseIndex(ScheduleTable? events, ScheduleTable? registrations,
        Func<string, int, EventScriptCallback>? callback = null, IEnumerable<int>? eventIds = null) =>
        Index(events, registrations, callback, eventIds, false);

    public static EventPhaseIndex EndIndex(ScheduleTable? events, ScheduleTable? registrations,
        Func<string, int, EventScriptCallback>? callback = null, IEnumerable<int>? eventIds = null) =>
        Index(events, registrations, callback, eventIds, true);

    private static EventStepInterval Interval(string? raw)
    {
        int? minutes = string.IsNullOrEmpty(raw) ? null : Prefix(raw, out _);
        string kind = raw switch
        {
            null => "missing", "" => "empty",
            _ => minutes switch { null => "unverified_integer_range", > 0 => "positive", < 0 => "negative", _ => "zero" }
        };
        return new(raw, minutes, kind, minutes > 0 ? minutes * 60L : null);
    }

    private static EventPhaseIndex Index(ScheduleTable? events, ScheduleTable? registrations,
        Func<string, int, EventScriptCallback>? callback, IEnumerable<int>? eventIds, bool endOnly)
    {
        var rows = new List<EventPhaseRow>();
        var resolved = new Dictionary<int, EventPhaseRegistration>();
        EventPhaseIndex Failure(string status) => new(status, rows, resolved, 0, Counts([]));
        if (events?.HasMembers != true) return Failure("event_table_unavailable");
        if (registrations?.HasMembers != true) return Failure("registration_table_unavailable");
        if (events.KeyColumn != 1 || registrations.KeyColumn != 0) return Failure("unexpected_key_column");
        if (events.ColumnTypes.ElementAtOrDefault(15) != 4) return Failure("unexpected_parameter_column_type");
        if (!endOnly && events.ColumnTypes[9] != 0) return Failure("unexpected_interval_column_type");
        if (callback == null) return Failure("callback_metadata_unavailable");

        // Physical lookup includes metadata rows and selects the last numeric match.
        var numeric = registrations.OrderedRows.Where(row => row.Cells.Count > 0)
            .Select(row => (Id: Prefix(row.Cells[0], out _), Row: row))
            .Where(item => item.Id >= 0).ToLookup(item => item.Id!.Value,
                item => new EventScriptRegistration(item.Row.Path, item.Row.Line, Cell(item.Row, 2)));
        var cached = new Dictionary<(string, int), EventScriptCallback>();
        EventScriptCallback Connection(string module, int slot)
        {
            if (module.Any(c => c > 127 || c == '\0')) return new(slot, "unsupported_connection_key");
            var key = (module.ToLowerInvariant(), slot);
            if (!cached.TryGetValue(key, out var result)) cached[key] = result = callback(module, slot);
            return result;
        }
        EventPhaseRegistration Resolve(int id)
        {
            var matches = numeric[id].ToArray();
            var selected = matches.LastOrDefault();
            string module = selected?.Module ?? "";
            var connections = new Dictionary<string, EventScriptCallback>();
            if (!endOnly)
            {
                connections["begin"] = Connection(module, 34);
                connections["step"] = Connection(module, 35);
            }
            connections["end"] = Connection(module, 36);
            return new(selected == null ? "registration_missing" : "registration_hit", matches,
                selected?.Line, module, connections);
        }

        var filter = eventIds?.ToHashSet();
        foreach (var row in events.OrderedRows)
        {
            string? type = Cell(row, 3);
            if (Prefix(type, out _) != 3 || (filter is { Count: > 0 } && !filter.Contains(row.EventId))) continue;
            string? raw = Cell(row, 15);
            string? first = string.IsNullOrEmpty(raw) ? null : raw.Split('*', 2)[0];
            int? id = first == null ? null : Prefix(first, out _);
            string status = first == null ? "empty_parameters" : "unverified_integer_range";
            if (id is int key)
            {
                if (!resolved.TryGetValue(key, out var registration)) resolved[key] = registration = Resolve(key);
                status = registration.State;
            }
            rows.Add(new(row.EventId, row.Path, row.Line, Cell(row, 2), type, raw, first, id, status,
                endOnly ? null : Interval(Cell(row, 9))));
        }
        return new("loaded", rows, resolved, events.OrderedRows.Count, Counts(rows.Select(row => row.ReferenceStatus)));
    }
}
