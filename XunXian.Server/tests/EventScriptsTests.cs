namespace Server;

static class EventScriptsTests
{
    static ScheduleRow Event(int id, string join = "7", string description = "1", string kind = "3",
        string parameters = "7*args", string minutes = "2") => new(id, "events", id + 10,
        ["", id.ToString(), "0", kind, "", "", "", "", "", minutes, "", "", "", "", "", parameters, join, description]);
    static ScheduleTable Events(params ScheduleRow[] rows) => new(rows, 1, [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,4]);
    static ScheduleRow Activity(int id, string method) => new(id, "activity", 12, ["", id.ToString(), "", "", "", "", "", method]);
    static ScheduleRow Script(int id, string module, int line = 2) => new(id, "registration", line, [id.ToString(), "", module]);
    static ScheduleTable Scripts(params ScheduleRow[] rows) => new(rows, 0, []);
    static EventScriptCallback Bind(string module, int slot) => new(slot, module == "Alpha" ? "resolved" : "connection_unresolved");

    [Test]
    static void ParticipationIndependentOfReference()
    {
        var events = Events(Event(4, "0", "65537"), Event(5, "", "2"), Event(6, "7*1", "3"),
            Event(7, description: "4"), Event(8, description: ""), Event(9, description: "2147483648"));
        var activity = new ScheduleTable([Activity(65537, "bad"), Activity(2, " +01tail "),
            Activity(3, "2147483648"), Activity(4, "-1")], 1, new int[8]);
        var report = WorldEventScripts.Report(events, activities: activity);
        Check.Equal("loaded", report.Status);
        Check.True(report.Events.Select(r => r.Participation!.Status).SequenceEqual(
            ["notify", "script", "invalid_method", "other_method", "description_zero", "invalid_description_id"]));
        Check.True(report.Events[0].Participation is { NotificationDescriptionId: 1, Method.Conversion: "no_decimal_prefix" });
        Check.True(report.Events[1].Participation!.Method is { Conversion: "decimal_prefix", Value: 1 });
        Check.Equal(1, report.ParticipationStatuses["script"]);
        Check.Equal(1, report.Statuses["zero_reference"]);
        Check.Equal(1, report.Statuses["empty_reference"]);
        Check.Equal(1, report.Statuses["invalid_reference"]);
        Check.Equal(3, report.Statuses["registration_table_unavailable"]);
    }

    [Test]
    static void ScriptReportPreservesRequestedIdsAndAmbiguity()
    {
        var events = Events(Event(2), Event(1), Event(1), Event(4, "8"), Event(5, "9"));
        var scripts = Scripts(Script(7, "Alpha"), Script(8, "bad/path"), Script(9, "B"), Script(9, "C"));
        var report = WorldEventScripts.Report(events, scripts, eventIds: [4, 1, 2, 3, 5, 2],
            sourcePaths: ["z/Alpha.c", "a/Alpha.c", "alpha.c", "Alpha.C"]);
        Check.True(report.Events.Select(r => r.EventId).SequenceEqual([4, 1, 2, 3, 5, 2]));
        Check.True(report.Events.Select(r => r.Status).SequenceEqual(["invalid_module", "event_ambiguous",
            "source_ambiguous", "event_missing", "registration_ambiguous", "source_ambiguous"]));
        Check.True(report.Events[2].Sources.SequenceEqual(["a/Alpha.c", "z/Alpha.c"]));
        Check.True(report.Events[2].Callback is { Slot: 37, State: "metadata_unavailable" });
        Check.Equal(4, report.ParticipationStatuses["activity_table_unavailable"]);
    }

    [Test]
    static void ScriptPhaseChecks()
    {
        var events = Events(Event(1, kind: "2"), Event(2, kind: "3x"), Event(3), Event(4, parameters: "0*"),
            Event(5, parameters: "*7"), new ScheduleRow(6, "short", 1, []));
        foreach (var (phase, slot) in new[] { ("begin", 34), ("step", 35), ("end", 36) })
        {
            var report = WorldEventScripts.Report(events, Scripts(Script(7, "Alpha")), phase: phase,
                sourcePaths: ["x/Alpha.c"], callback: Bind);
            Check.True(report.Events.Select(r => r.Status).SequenceEqual(["event_type_not_applicable", "invalid_event_type",
                "source_found", "registration_missing", "invalid_reference", "event_type_missing"]));
            Check.True(report.Events[2] is { RegistrationId: 7, Participation: null, Callback.State: "resolved" });
            Check.Equal(slot, report.Events[2].Callback!.Slot);
        }
    }

    [Test]
    static void ScriptIndexUsesPhysicalOrderAndNumericPrefixes()
    {
        var events = Events(Event(5, kind: "3x", parameters: "7tail*0", minutes: "3m"), Event(5, minutes: "-1"),
            Event(2, parameters: ""), Event(1, parameters: "2147483648"), Event(9, kind: "1"));
        var scripts = Scripts(Script(7, "First"), Script(7, "Alpha", 3));
        var index = WorldEventScripts.PhaseIndex(events, scripts, Bind);
        Check.Equal(5, index.TotalEventRecords);
        Check.True(index.Events.Select(r => r.EventId).SequenceEqual([5, 5, 2, 1]));
        Check.Equal(2, index.ReferenceStatuses["registration_hit"]);
        Check.Equal("empty_parameters", index.Events[2].ReferenceStatus);
        Check.Equal("unverified_integer_range", index.Events[3].ReferenceStatus);
        Check.True(index.Events[0].StepInterval is { IntervalSeconds: 180 });
        Check.True(index.Events[1].StepInterval is { Kind: "negative", IntervalSeconds: null });
        Check.True(index.Registrations[7] is { SelectedNumericRow: 3, Module: "Alpha", Connections.Count: 3 });
        var end = WorldEventScripts.EndIndex(events, scripts, Bind, [5]);
        Check.Equal(2, end.Events.Count);
        Check.Equal(36, end.Registrations[7].Connections.Single().Value.Slot);
        Check.True(end.Events.All(row => row.StepInterval == null));
    }

    [Test]
    static void ScriptTableGuards()
    {
        Check.Equal("event_table_unavailable", WorldEventScripts.Report(null).Status);
        Check.Equal("unexpected_key_column", WorldEventScripts.Report(Scripts()).Status);
        var events = Events(Event(1));
        var bad = new ScheduleTable([Activity(1, "1")], 1, []);
        Check.Equal("unexpected_method_type", WorldEventScripts.Report(events, activities: bad).Events[0].Participation!.Status);
        Check.Equal("unexpected_parameter_column_type", WorldEventScripts.EndIndex(bad, Scripts(), Bind).Status);
        Check.Equal("callback_metadata_unavailable", WorldEventScripts.PhaseIndex(events, Scripts()).Status);
    }
}
