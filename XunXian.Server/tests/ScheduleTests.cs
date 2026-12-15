namespace Server;

static class ScheduleTests
{
    static readonly int[] Types = [1, 0, 0, 0, 0, 4, 4, 4, 4, 0];
    static readonly DateTime Sunday = new(2014, 1, 5, 11, 0, 0);
    static ScheduleTable Table(params ScheduleRow[] rows) => new(rows, 1, Types);
    static ScheduleRow Row(int id, string period = "3", string first = "", string last = "",
        string start = "11*0", string end = "23*0", string interval = "", string flag = "1") =>
        new(id, "synthetic", id + 1, ["event", id.ToString(), flag, "3", period, first, last, start, end, interval]);

    [Test]
    static void SchedulePeriodsAndInclusiveDates()
    {
        var table = Table(Row(1, "0", "1*1", "1*5", interval: "30"), Row(2, "1", "1", "5", interval: "3"),
            Row(3, "2", "5", "7", interval: "0"), Row(4), Row(5, "4", "2014*1*1", "2014*1*5", interval: "60"));
        var start = WorldEventSchedule.Report(table, at: Sunday);
        var end = WorldEventSchedule.Report(table, at: Sunday.AddHours(12));
        Check.Equal(5, start.Statuses["loaded"]);
        Check.True(start.Events.Select(e => e.PeriodKind).SequenceEqual(["annual", "monthly", "weekly", "daily", "dated"]));
        Check.True(start.Events.Select(e => e.StepIntervalSeconds).SequenceEqual([1800L, 180L, null, null, 3600L]));
        Check.True(start.Events.All(e => e.Evaluation!.InsideSchedule));
        Check.True(end.Events.All(e => e.Evaluation is { DateMatches: true, TimeMatches: false }));
        Check.Equal(7, start.Events[2].Evaluation!.Calendar.Weekday);
    }

    [Test]
    static void ScheduleMidnightAndReversedRanges()
    {
        var table = Table(Row(1, start: "23*0", end: "24*0"), Row(2, start: "23", end: "1"),
            Row(3, "4", "2014*12*25", "2014*1*3"), Row(4, "2", "7", "1"), Row(5, "2", "", "7"),
            Row(6, start: "", end: ""), Row(7));
        var plan = WorldEventSchedule.Plan(table, null, Sunday.Date.AddMinutes(1439));
        var states = plan.Events.Select(e => e.Current!).ToArray();
        Check.Equal(Sunday.Date.AddDays(1), states[0].Calendar.Evaluation!.End);
        Check.Equal("24*0", states[0].Calendar.Fields!["time_end"].Raw);
        Check.True(states[5].Calendar.Fields!["time_start"].Value is int[] { Length: 0 });
        Check.True(states.Select(s => s.TimingPhase).SequenceEqual(["inside_window", "empty_or_reversed_window",
            "outside_date", "outside_date", "outside_date", "empty_or_reversed_window", "after_end"]));
    }

    [Test]
    static void ScheduleCalendarAndFieldErrors()
    {
        var table = Table(Row(1, "4", "2014*0*1", "2014*1*5"), Row(2, "4", "2014*1*0", "2014*1*5"),
            Row(3, "4", "2014*2*31", "2014*3*5"), Row(4, start: "bad", interval: "5"),
            Row(5, "5"), Row(6, start: "2147483647"), Row(7, interval: "2147483648"),
            Row(8) with { Cells = ["event", "8", "1", "3", "3"] }, Row(9), Row(9));
        Check.True(WorldEventSchedule.Report(table).Events[0] is { Status: "loaded", Evaluation: null });
        var report = WorldEventSchedule.Report(table, Enumerable.Range(1, 10), new DateTime(2014, 3, 3));
        var events = report.Events;
        Check.True(events.Select(e => e.Status).SequenceEqual(["unsupported_calendar_value", "unsupported_calendar_value",
            "loaded", "invalid_schedule_field", "unsupported_period", "unsupported_calendar_value", "invalid_schedule_field",
            "missing_schedule_column", "event_ambiguous", "event_missing"]));
        Check.Equal(new DateOnly(2014, 3, 3), (DateOnly)events[2].Evaluation!.Calendar.Start!);
        Check.Equal(7, events[3].Column);
        Check.Equal(5, (int)events[3].Fields!["interval_minutes"].Value!);
        Check.Equal(5, events[7].Column);
    }

    [Test]
    static void ScheduleTableValidation()
    {
        Check.Equal("event_table_unavailable", WorldEventSchedule.Report(null).Status);
        Check.Equal("event_table_unavailable", WorldEventSchedule.Report(new([], 1, Types, false)).Status);
        Check.Equal("unexpected_key_column", WorldEventSchedule.Report(new([], 2, Types)).Status);
        Check.Equal("unexpected_schedule_column_types", WorldEventSchedule.Report(new([], 1, [0])).Status);
        foreach (var kind in new[] { DateTimeKind.Utc, DateTimeKind.Local })
        {
            try { WorldEventSchedule.Report(null, at: DateTime.SpecifyKind(Sunday, kind)); }
            catch (ArgumentException ex) when (ex.ParamName == "at") { continue; }
            throw new Exception("Expected a civil time without a time zone");
        }
    }

    [Test]
    static void SchedulePlanComparesValuesAndProvenance()
    {
        var prior = Table(Row(1), Row(2), Row(3), Row(5));
        var table = Table(Row(1), Row(2, start: "11**0"), Row(4), Row(5) with { Line = 30 });
        var changes = WorldEventSchedule.Plan(table, prior, Sunday.AddSeconds(-1)).Events;
        Check.True(changes.Select(e => e.EventId).SequenceEqual([1, 2, 4, 5, 3]));
        Check.True(changes.Select(e => e.Change).SequenceEqual(["unchanged", "changed", "added", "changed", "removed"]));
        Check.Equal("event_missing", changes[2].Previous!.State);
        Check.Equal("event_missing", changes[4].Current!.State);
        Check.Equal(1d, changes[0].Current!.SecondsUntilStart);
        Check.True(changes[1].Current!.Calendar.Fields!["time_start"].Value is int[] parts && parts is [11, 0, 0]);
        Check.Equal(1, WorldEventSchedule.Plan(table, prior, Sunday, [2, 2]).Events.Count);
        Check.Equal(2, WorldEventSchedule.Report(table, [2, 2]).Events.Count);
    }

    [Test]
    static void ScheduleSwitchAndUnknownComparison()
    {
        var table = Table(Row(1), Row(2, flag: ""), Row(3, flag: "bad"), Row(4, start: "12", flag: "bad"),
            Row(5, period: "9", flag: "2"), Row(6, period: "9"));
        var plan = WorldEventSchedule.Plan(table, new([], 0, Types), Sunday);
        Check.True(plan.Events.All(e => e.Change == null && e.Previous == null));
        Check.True(plan.Events.Select(e => e.Current!.State).SequenceEqual(["configured_window", "disabled",
            "calendar_or_switch_unavailable", "outside_window", "disabled", "calendar_or_switch_unavailable"]));
    }
}
