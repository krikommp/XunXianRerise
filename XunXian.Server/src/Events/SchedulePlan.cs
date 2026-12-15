namespace Server;

public sealed record ScheduleState(string State, string? TimingPhase, double? SecondsUntilStart,
    ScheduleFlag? ConfigurationSwitch, ScheduleEvent Calendar);
public sealed record ScheduleTransition(int EventId, string? Change, ScheduleState? Current, ScheduleState? Previous);
public sealed record SchedulePlan(DateTime At, string Status, string? PriorStatus, IReadOnlyList<ScheduleTransition> Events)
{
    public string Scope => "offline_resident_event_plan";
}

public static partial class WorldEventSchedule
{
    private static ScheduleState Project(ScheduleTable table, ScheduleEvent timing, DateTime at)
    {
        var flag = timing.Source == null ? null : ConfiguredFlag(table, timing.EventId);
        var window = timing.Evaluation;
        string state = flag switch
        {
            null => timing.Status,
            { Enabled: false } => "disabled",
            _ => ConditionMatch(flag.Enabled, window?.InsideSchedule) switch
            {
                true => "configured_window",
                false => "outside_window",
                null => "calendar_or_switch_unavailable"
            }
        };
        string? phase = window switch
        {
            null => null,
            { DateMatches: false } => "outside_date",
            _ when window.Start >= window.End => "empty_or_reversed_window",
            _ when at < window.Start => "before_start",
            { InsideSchedule: true } => "inside_window",
            _ => "after_end"
        };
        double? delay = phase == "before_start" ? (window!.Start - at).TotalSeconds : null;
        return new(state, phase, delay, flag, timing);
    }

    private static string Change(ScheduleState current, ScheduleState previous)
    {
        if (previous.State == "event_missing" && current.State != "event_missing") return "added";
        if (current.State == "event_missing" && previous.State != "event_missing") return "removed";
        // At a common civil time, the same raw fields produce the same parsed vectors and evaluation.
        var a = current.Calendar;
        var b = previous.Calendar;
        bool same = a.Status == b.Status && a.Source == b.Source &&
            current.ConfigurationSwitch == previous.ConfigurationSwitch &&
            Columns.Keys.All(key => a.Fields?[key].Raw == b.Fields?[key].Raw);
        return same ? "unchanged" : "changed";
    }

    public static SchedulePlan Plan(ScheduleTable table, ScheduleTable? prior, DateTime at, IEnumerable<int>? eventIds = null)
    {
        var ids = eventIds?.Distinct().ToArray();
        if (ids == null || ids.Length == 0) ids = table.EventIds.Union(prior?.EventIds ?? []).ToArray();
        var (status, currentRows) = ScheduledInputs(table, ids, at);
        var current = currentRows.ToDictionary(row => row.EventId, row => Project(table, row, at));
        string? priorStatus = null;
        var previous = new Dictionary<int, ScheduleState>();
        if (prior != null)
        {
            var inputs = ScheduledInputs(prior, ids, at);
            priorStatus = inputs.Status;
            foreach (var row in inputs.Events) previous.Add(row.EventId, Project(prior, row, at));
        }
        var events = new List<ScheduleTransition>();
        foreach (var id in ids)
        {
            var now = current.GetValueOrDefault(id);
            var old = previous.GetValueOrDefault(id);
            events.Add(new(id, now != null && old != null ? Change(now, old) : null, now, old));
        }
        return new(at, status, priorStatus, events);
    }
}
