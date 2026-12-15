using System.Globalization;

namespace Server;

public sealed record ScheduleRow(int EventId, string Path, int Line, IReadOnlyList<string> Cells);

// A loaded table can contain duplicate keys, even across different members.
public sealed class ScheduleTable
{
    private readonly ScheduleRow[] orderedRows;
    internal ILookup<int, ScheduleRow> ByKey { get; }
    public IReadOnlyList<ScheduleRow> OrderedRows => orderedRows;
    public IEnumerable<int> EventIds => ByKey.Select(group => group.Key);
    public int KeyColumn { get; }
    public IReadOnlyList<int> ColumnTypes { get; }
    public bool HasMembers { get; }

    public ScheduleTable(IEnumerable<ScheduleRow> rows,int keyColumn,IReadOnlyList<int> columnTypes,bool hasMembers=true)
    {
        orderedRows=rows.ToArray();
        ByKey=orderedRows.ToLookup(row=>row.EventId);
        KeyColumn=keyColumn;
        ColumnTypes=columnTypes.ToArray();
        HasMembers=hasMembers;
    }
}

public sealed record ScheduleSource(string Path, int Line);
public sealed record ScheduleField(string? Raw, object? Value);
public sealed record ScheduleFlag(string? Raw, int? Value)
{
    public int Column => 2;
    public bool? Enabled => Value.HasValue ? Value == 1 : null;
}
public sealed record ScheduleEvent(int EventId, string Status, ScheduleSource? Source = null,
    IReadOnlyDictionary<string, ScheduleField>? Fields = null, int? Column = null, string? PeriodKind = null,
    long? StepIntervalSeconds = null, ScheduleEvaluation? Evaluation = null);
public sealed record ScheduleReport(string Status, DateTime? At, IReadOnlyList<ScheduleEvent> Events,
    IReadOnlyDictionary<string, int> Statuses)
{
    public string Scope => "offline_world_event_schedule_inputs";
    public int Table => 3;
    public IReadOnlyDictionary<string, int> Columns => WorldEventSchedule.Columns;
}

public static partial class WorldEventSchedule
{
    internal static readonly IReadOnlyDictionary<string, int> Columns = new Dictionary<string, int>
    {
        ["period"] = 4, ["date_start"] = 5, ["date_end"] = 6,
        ["time_start"] = 7, ["time_end"] = 8, ["interval_minutes"] = 9
    }.AsReadOnly();
    private static readonly string[] Periods = ["annual", "monthly", "weekly", "daily", "dated"];

    private static int? Number(string? raw)
    {
        if (raw == "") return 0;
        return raw != null && !raw.Contains('\0') && int.TryParse(raw.Trim(), NumberStyles.AllowLeadingSign,
            CultureInfo.InvariantCulture, out int value) ? value : null;
    }

    private static int[]? Vector(string raw)
    {
        if (raw == "") return [];
        var parts = raw.Split('*');
        var values = new int[parts.Length];
        for (int i = 0; i < values.Length; i++)
        {
            if (Number(parts[i]) is not int value) return null;
            values[i] = value;
        }
        return values;
    }

    public static ScheduleFlag ConfiguredFlag(ScheduleTable table, int eventId)
    {
        var raw = table.ByKey[eventId].Single().Cells.ElementAtOrDefault(2);
        return new(raw, Number(raw));
    }

    public static bool? ConditionMatch(bool? enabled, bool? comparison) => enabled & comparison;

    private static ScheduleEvent Decode(ScheduleTable table, int id, DateTime? at)
    {
        var matches = table.ByKey[id];
        if (!matches.Any()) return new(id, "event_missing");
        if (matches.Count() > 1) return new(id, "event_ambiguous");
        var row = matches.Single();
        var fields = new Dictionary<string, ScheduleField>();
        var result = new ScheduleEvent(id, "loaded", new(row.Path, row.Line), fields);
        foreach (var (name, column) in Columns)
        {
            string? raw = row.Cells.ElementAtOrDefault(column);
            object? value = raw != null && column is >= 5 and <= 8 ? Vector(raw) : Number(raw);
            fields[name] = new(raw, value);
            if (value == null && result.Column == null)
                result = result with { Column = column, Status = raw == null ? "missing_schedule_column" : "invalid_schedule_field" };
        }
        if (result.Column != null) return result;
        int period = (int)fields["period"].Value!;
        if (period < 0 || period >= Periods.Length) return result with { Status = "unsupported_period" };
        int interval = (int)fields["interval_minutes"].Value!;
        result = result with { PeriodKind = Periods[period], StepIntervalSeconds = interval > 0 ? interval * 60L : null };
        if (at == null) return result;
        try { return result with { Evaluation = Evaluate(period, fields, at.Value) }; }
        catch (ArgumentOutOfRangeException) { return result with { Status = "unsupported_calendar_value" }; }
    }

    public static (string Status, ScheduleEvent[] Events) ScheduledInputs(ScheduleTable? table,
        IEnumerable<int>? eventIds = null, DateTime? at = null)
    {
        if (at.HasValue && at.Value.Kind != DateTimeKind.Unspecified)
            throw new ArgumentException("Schedule comparison requires a local date and time without a time zone", nameof(at));
        if (table == null || !table.HasMembers) return ("event_table_unavailable", []);
        if (table.KeyColumn != 1) return ("unexpected_key_column", []);
        if (!table.ColumnTypes.Skip(4).Take(6).SequenceEqual([0, 4, 4, 4, 4, 0]))
            return ("unexpected_schedule_column_types", []);
        var ids = eventIds?.ToArray();
        var selected = ids is { Length: > 0 } ? ids : table.EventIds;
        return ("loaded", selected.Select(id => Decode(table, id, at)).ToArray());
    }

    public static ScheduleReport Report(ScheduleTable? table, IEnumerable<int>? eventIds = null, DateTime? at = null)
    {
        var (status, events) = ScheduledInputs(table, eventIds, at);
        return new(status, at, events, events.CountBy(row => row.Status).ToDictionary());
    }
}
