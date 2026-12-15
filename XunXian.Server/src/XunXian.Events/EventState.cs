namespace Server;

public sealed record EventChecks(bool? EnabledAndDateMatch, bool? EnabledAndScheduleMatch);
public sealed record EventStateRow(int EventId, ScheduleEvent Calendar, EventScriptReference JoinInputs,
    ScheduleFlag? ConfigurationSwitch, EventChecks? Checks);
public sealed record EventStateReport(string Status, DateTime At, string CalendarStatus, string ParticipationStatus,
    IReadOnlyList<EventStateRow> Events)
{
    public bool RuntimeStateObserved => false;
    public object Summary => new
    {
        Events = Events.Count,
        Enabled = Events.Count(e => e.ConfigurationSwitch?.Enabled == true),
        InsideSchedule = Events.Count(e => e.Calendar.Evaluation?.InsideSchedule == true),
        EnabledAndDateMatch = Events.Count(e => e.Checks?.EnabledAndDateMatch == true),
        EnabledAndScheduleMatch = Events.Count(e => e.Checks?.EnabledAndScheduleMatch == true)
    };
}

public static class WorldEventState
{
    public static EventStateReport Report(ScheduleTable? events, DateTime at, IEnumerable<int>? eventIds = null,
        ScheduleTable? registrations = null, ScheduleTable? activities = null)
    {
        var ids = eventIds?.ToArray();
        var schedule = WorldEventSchedule.Report(events, ids, at);
        var join = WorldEventScripts.Report(events, registrations, activities, ids);
        if (schedule.Status != "loaded" || join.Status != "loaded")
            return new("event_inputs_unavailable", at, schedule.Status, join.Status, []);
        if (schedule.Events.Count != join.Events.Count) throw new InvalidDataException("event report lengths differ");
        List<EventStateRow> rows = [];
        for (int i = 0; i < schedule.Events.Count; i++)
        {
            var timing = schedule.Events[i];
            var route = join.Events[i];
            if (timing.EventId != route.EventId) throw new InvalidDataException("event report identities differ");
            var flag = timing.Source == null ? null : WorldEventSchedule.ConfiguredFlag(events!, timing.EventId);
            var checks = flag == null ? null : new EventChecks(
                WorldEventSchedule.ConditionMatch(flag.Enabled, timing.Evaluation?.DateMatches),
                WorldEventSchedule.ConditionMatch(flag.Enabled, timing.Evaluation?.InsideSchedule));
            rows.Add(new(timing.EventId, timing, route, flag, checks));
        }
        return new("loaded", at, schedule.Status, join.Status, rows);
    }
}
