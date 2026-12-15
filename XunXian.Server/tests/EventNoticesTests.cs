namespace Server;

static class EventNoticesTests
{
    static readonly int[] Types = Enumerable.Repeat(4, 17).ToArray();
    static ScheduleTable Table(params ScheduleRow[] rows) => new(rows, 1, Types);
    static ScheduleRow Row(int id, string scope = "0", string begin = "", string kind = "3") =>
        new(id, "events", id + 1, ["name", id.ToString(), "0", kind, "", "", "", "", "", "", begin, "", "", scope, "", "args"]);

    [Test]
    static void NoticeSelectionAndCounts()
    {
        var first = Row(5, "0*2", " +65537x**-2*2147483648*bad", "3x");
        var second = Row(5) with { Path = "other", Cells = [.. first.Cells.Take(10), "", "4", "5*6"] };
        var report = WorldEventNotices.Index(Table(first, Row(6), Row(5, kind: "2"), second), [5, 5]);
        Check.Equal("loaded", report.Status);
        Check.Equal(4, report.TotalEventRecords);
        Check.True(report.Events.Select(e => e.Path).SequenceEqual(["events", "other"]));
        var e = report.Events[0];
        Check.True(e is { EnabledRaw: "0", ScriptParametersRaw: "args", ScopeField.State: "default_broadcast" });
        Check.Equal(0, e.ScopeField.Targets.Count);
        var items = e.Notices["begin"].Candidates;
        Check.True(items[0] is { Ordinal: 0, Raw: " +65537x", Id: 65537, ClientTextKey: 1, RequestState: "configured_scope" });
        Check.True(items.Select(c => c.Id).SequenceEqual([65537, 0, -2, null, 0]));
        Check.Equal("nonpositive_id", items[1].RequestState);
        Check.Equal("unverified_integer_range", items[3].RequestState);
        Check.Equal("empty", e.Notices["end"].State);
        Check.Equal("missing_column", report.Events[1].ScopeField.State);
        Check.Equal("scope_unavailable", report.Events[1].Notices["end"].Candidates.Single().RequestState);
        Check.Equal(1, report.CandidateCountDistribution!["step"][2]);
        Check.Equal(1, report.CandidateCountDistribution["begin"][0]);
        Check.True(report.ClientText == null);
    }

    [Test]
    static void NoticeTargets()
    {
        var area = new ScheduleRow(7, "areas", 13, [.. Enumerable.Repeat("", 16), "42*43"]);
        var duplicate = area with { EventId = 8 };
        var table = Table(Row(1, "1*11"), Row(2, "2*65535*32768*65536"), Row(3, "3*7*8*9*2147483648"),
            Row(4, "9*1"), Row(5, ""), Row(6) with { Cells = ["", "6", "1", "3"] });
        var events = WorldEventNotices.Index(table, [], Table(area, duplicate, duplicate)).Events;
        Check.True(events[0].ScopeField.Targets.Single() is { SceneId: 11, State: "scene_lookup_required" });
        Check.True(events[1].ScopeField.Targets.Select(t => t.SignedRoute).SequenceEqual([-1, -32768, 0]));
        var targets = events[2].ScopeField.Targets;
        Check.True(targets[0] is { OwnerScenesRaw: "42*43", SceneId: 42, AreaPath: "areas", AreaLine: 13 });
        Check.True(targets.Select(t => t.State).SequenceEqual(["scene_area_lookup_required", "area_ambiguous",
            "area_missing", "unverified_integer_range"]));
        Check.Equal("unsupported_mode", events[3].ScopeField.State);
        Check.Equal("empty", events[4].ScopeField.State);
        Check.Equal("missing_column", events[5].Notices["begin"].State);
        string State(ScheduleTable? areas) => WorldEventNotices.Index(table, [3], areas).Events.Single().ScopeField.Targets[0].State;
        Check.Equal("area_table_unavailable", State(null));
        Check.Equal("unexpected_area_table_schema", State(new([], 1, [])));
    }

    [Test]
    static void NoticeClientText()
    {
        var table = Table(Row(1, "9", "3*2*1*65536*65537*0"));
        var duplicate = new ScheduleRow(2, "texts", 8, ["2"]);
        var texts = new ScheduleTable([new(0, "texts", 1, ["0", "hello", "a", "b"]),
            new(1, "texts", 2, ["1"]), duplicate, duplicate], 0, []);
        var entries = WorldEventNotices.Index(table, clientText: texts).ClientText!.Entries;
        Check.True(entries.Keys.SequenceEqual([0, 1, 2, 3]));
        Check.True(entries[0] is { State: "resolved", TextRead: "hello", Line: 1 });
        Check.Equal("b", entries[0].DisplayColumnsRaw!["3"]);
        Check.True(entries[1] is { State: "missing_column", TextRaw: null, TextRead: "" });
        Check.Equal("ambiguous", entries[2].State);
        Check.Equal("missing", entries[3].State);
        Check.Equal("unexpected_table_schema", WorldEventNotices.Index(table, clientText: table).ClientText!.Status);
        Check.Equal("table_unavailable", WorldEventNotices.Index(table, clientText: new([], 0, [], false)).ClientText!.Status);
    }

    [Test]
    static void NoticeTableValidation()
    {
        Check.Equal("event_table_unavailable", WorldEventNotices.Index(null).Status);
        Check.Equal("event_table_unavailable", WorldEventNotices.Index(new([], 1, Types, false)).Status);
        Check.Equal("unexpected_table_schema", WorldEventNotices.Index(new([], 0, Types)).Status);
        Check.Equal("unexpected_table_schema", WorldEventNotices.Index(new([], 1, Types[..13])).Status);
        Check.Equal("loaded", WorldEventNotices.Index(Table()).Status);
    }
}
