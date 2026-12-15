namespace Server;

static class EventRuntimeTests
{
    static readonly DateTime Before = new(2014, 1, 7, 9, 55, 0);
    static ScheduleTable Table(params ScheduleRow[] rows) => new(rows, 1,
        [0, 0, 0, 0, 0, 4, 4, 4, 4, 0, 0, 0, 0, 0, 0, 4, 0, 0]);
    static ScheduleRow Row(int id, int detail = 80, string enabled = "1", string type = "3",
        string period = "3", string date = "", string end = "11*0") => new(id, "synthetic", id + 2,
        ["", id.ToString(), enabled, type, period, date, date, "10*0", end, "", "", "", "", "", "", "", "", detail.ToString()]);

    [Test]
    static void EventRuntimeReusesObjectAndReschedules()
    {
        var runtime = new WorldEventRuntime();
        var original = runtime.Initialize(Table(Row(7)), Before).Events.Single();
        var reload = runtime.Reconcile(Table(Row(7, 81)), Before);
        var updated = reload.Events.Single();
        Check.True(original is { State: 1, DetailId: 80, Timers: [{ HandleId: 1, DelaySteps: 7500 }] });
        Check.Equal(original.ObjectId, updated.ObjectId);
        Check.True(updated is { State: 1, DetailId: 81, Timers: [{ HandleId: 2, DelaySteps: 7500 }] });
        Check.True(reload.Trace!.Select(step => step.Action).SequenceEqual(
            ["reset_and_init", "cancel_timer", "refresh_detail", "schedule_timer"]));
        Check.True(reload.Trace![1].HandleId == 1);
    }

    [Test]
    static void EventRuntimeRunningKeepsRowAndTimers()
    {
        var runtime = new WorldEventRuntime();
        runtime.Initialize(Table(Row(7)), Before);
        var running = runtime.Transition(7, WorldEventRuntime.Running).Event;
        foreach (var table in new[] { Table(), Table(Row(7, 81, "0")) })
        {
            var reload = runtime.Reconcile(table, Before);
            Check.Equal(running, reload.Events.Single());
            Check.True(reload.Trace is [{ Action: "skip_running", ObjectId: 1, EventId: 7 }]);
        }
        runtime.Transition(7, WorldEventRuntime.WindowClosed);
        Check.True(runtime.Reconcile(Table(), Before).Events.Single() is { State: 0, Timers: [] });
    }

    [Test]
    static void EventRuntimeMissingRetainsObjectAndCancelsOnce()
    {
        var runtime = new WorldEventRuntime();
        runtime.Initialize(Table(Row(7)), Before);
        var reload = runtime.Reconcile(Table(), Before);
        Check.True(reload.Events.Single() is { ObjectId: 1, State: 0, Timers: [], DetailId: 80 });
        Check.True(reload.Trace!.Select(step => step.Action).SequenceEqual(
            ["invalidate_missing", "cancel_timer", "refresh_detail"]));
        Check.True(runtime.Reconcile(Table(), Before).Trace is []);
    }

    [Test]
    static void EventRuntimeFiltersAdditionsAndBeginsImmediately()
    {
        var runtime = new WorldEventRuntime();
        runtime.Initialize(Table(Row(7), Row(8)), Before, [7]);
        var table = Table(Row(8, 82), Row(9));
        var start = Before.AddMinutes(5);
        var reload = runtime.Reconcile(table, start, [8]);
        Check.True(reload.Events is [{ EventId: 7, State: 0, Timers: [] },
            { EventId: 8, ObjectId: 2, State: 1, Timers: [], BeginRequests: 1 }]);
        runtime.Reconcile(table, start, []);
        Check.True(runtime.State([8]).Events is [{ BeginRequests: 2 }]);
        Check.True(runtime.State([]).Events is []);
        Check.Equal(2, runtime.State().Events.Count);
    }

    [Test]
    static void EventRuntimeWindowSwitchAndOffsets()
    {
        var runtime = new WorldEventRuntime();
        var after = runtime.Initialize(Table(Row(1), Row(2, period: "2", date: "1", end: "12*0"),
            Row(3, enabled: "0"), Row(4, end: "9*0")), Before.AddMinutes(65));
        Check.True(after.Events.Select(item => item.State).SequenceEqual([3, 0, 0, 3]));
        Check.True(after.Events.All(item => item.Timers.Count == 0));
        var offset = runtime.Initialize(Table(Row(5, type: "5"), Row(7, type: "7")), Before, randomOffsetMod10: 2);
        Check.True(offset.Events.Select(item => item.Timers.Single().DelaySteps).SequenceEqual([10500L, 7650L]));
        Check.Equal(5, offset.Events[0].ObjectId);
        var custom = new WorldEventRuntime(10).Initialize(Table(Row(7, type: "7")), Before.AddMinutes(5), randomOffsetMod10: -8);
        Check.Equal(60L, custom.Events.Single().Timers.Single().DelaySteps);
    }

    [Test]
    static void EventRuntimeAmbiguousAndZeroKeys()
    {
        var runtime = new WorldEventRuntime();
        runtime.Initialize(Table(Row(7)), Before);
        var table = Table(Row(7), Row(7), Row(8), Row(8), Row(0));
        var reload = runtime.Reconcile(table, Before);
        Check.True(reload.Events is [{ State: 0 }, { EventId: 8, State: 0 }, { EventId: 0 }]);
        Check.Equal(4, runtime.Reconcile(table, Before).Events.Count);
        Check.Equal(5, runtime.Initialize(table, Before).Events.Count);
        try { runtime.Transition(7, WorldEventRuntime.Running); }
        catch (InvalidOperationException) { return; }
        throw new Exception("Expected duplicate runtime objects to prevent transition");
    }
}
