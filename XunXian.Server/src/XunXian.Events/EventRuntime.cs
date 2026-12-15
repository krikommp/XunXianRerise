using System.Globalization;

namespace Server;

public sealed record EventRuntimeTimer(int HandleId, int Kind, long DelaySteps);
public sealed record WorldEventObject(int ObjectId, int EventId, int State = 0, int EventType = 0,
    int DetailId = 0, int? RowLine = null, string? EnabledRaw = null, int BeginRequests = 0)
{
    public IReadOnlyList<EventRuntimeTimer> Timers { get; init; } = [];
}
public sealed record EventRuntimeStep(string Action, int ObjectId, int EventId, int? RowLine = null,
    int? DetailId = null, int? State = null, int? HandleId = null, int? Kind = null, long? DelaySteps = null);
public sealed record EventRuntimeReport(string Operation, IReadOnlyList<WorldEventObject> Events,
    DateTime? At = null, IReadOnlyList<EventRuntimeStep>? Trace = null)
{
    public string Scope => "offline_world_event_runtime";
}
public sealed record EventRuntimeTransition(WorldEventObject Event)
{
    public string Scope => "offline_world_event_runtime";
    public string Operation => "transition";
}

// Offline only. Timer handles and begin requests describe work without dispatching it.
public sealed class WorldEventRuntime(int logicFps = 25)
{
    public const int Inactive = 0, Waiting = 1, Running = 2, WindowClosed = 3;
    private readonly List<WorldEventObject> events = [];
    private int nextObjectId = 1;
    private int nextTimerId = 1;

    public EventRuntimeReport Initialize(ScheduleTable table, DateTime at, IEnumerable<int>? eventIds = null,
        int randomOffsetMod10 = 0) => Apply(table, at, eventIds, randomOffsetMod10, initialize: true);

    public EventRuntimeReport Reconcile(ScheduleTable table, DateTime at, IEnumerable<int>? eventIds = null,
        int randomOffsetMod10 = 0) => Apply(table, at, eventIds, randomOffsetMod10, initialize: false);

    private EventRuntimeReport Apply(ScheduleTable table, DateTime at, IEnumerable<int>? eventIds,
        int randomOffsetMod10, bool initialize)
    {
        var selected = eventIds?.ToHashSet();
        var plan = WorldEventSchedule.Plan(table, null, at);
        var states = plan.Events.ToDictionary(item => item.EventId, item => item.Current);
        var trace = new List<EventRuntimeStep>();
        int offset = (randomOffsetMod10 % 10 + 10) % 10;
        if (initialize) events.Clear();

        // Selection limits additions only. Every resident participates in the first pass.
        for (int i = 0; i < events.Count; i++)
        {
            var item = events[i];
            if (item.State == Running)
            {
                trace.Add(new("skip_running", item.ObjectId, item.EventId));
                continue;
            }
            var rows = table.ByKey[item.EventId];
            if (rows.Count() == 1)
                events[i] = Reset(item, rows.Single(), states[item.EventId], offset, trace);
            else if (item.State != Inactive)
            {
                trace.Add(new("invalidate_missing", item.ObjectId, item.EventId));
                events[i] = Refresh(item, Inactive, trace);
            }
        }

        var resident = events.Select(item => item.EventId).ToHashSet();
        foreach (var row in table.OrderedRows)
        {
            int id = row.EventId;
            if (selected != null && !selected.Contains(id)) continue;
            if (!initialize && id != 0 && !resident.Add(id)) continue;
            var item = Reset(new(nextObjectId++, id), row, states[id], offset, trace);
            events.Add(item);
            trace.Add(new("append_object", item.ObjectId, id));
        }
        return new(initialize ? "initialize" : "reconcile", events.ToArray(), at, trace);
    }

    private static WorldEventObject Refresh(WorldEventObject item, int state, List<EventRuntimeStep> trace)
    {
        foreach (var timer in item.Timers)
            trace.Add(new("cancel_timer", item.ObjectId, item.EventId, HandleId: timer.HandleId));
        trace.Add(new("refresh_detail", item.ObjectId, item.EventId, DetailId: item.DetailId, State: state));
        return item with { State = state, Timers = [] };
    }

    private WorldEventObject Reset(WorldEventObject item, ScheduleRow row, ScheduleState? schedule,
        int offset, List<EventRuntimeStep> trace)
    {
        int Number(int column) => row.Cells.ElementAtOrDefault(column) is { Length: > 0 } raw
            ? int.Parse(raw, CultureInfo.InvariantCulture) : 0;
        item = item with { RowLine = row.Line, EnabledRaw = row.Cells.ElementAtOrDefault(2),
            EventType = Number(3), DetailId = Number(17) };
        trace.Add(new("reset_and_init", item.ObjectId, item.EventId, row.Line, item.DetailId));
        int state = schedule?.ConfigurationSwitch?.Enabled != true ? Inactive : schedule.TimingPhase switch
        {
            "empty_or_reversed_window" or "after_end" => WindowClosed,
            "before_start" or "inside_window" => Waiting,
            _ => Inactive
        };
        item = Refresh(item, state, trace);
        if (state != Waiting) return item;

        long seconds = (long)(schedule!.SecondsUntilStart ?? 0);
        seconds += item.EventType switch { 5 => 60 * offset, 7 => 3 * offset, _ => 0 };
        if (seconds == 0)
        {
            trace.Add(new("begin_immediate", item.ObjectId, item.EventId));
            return item with { BeginRequests = item.BeginRequests + 1 };
        }
        var timer = new EventRuntimeTimer(nextTimerId++, 0, seconds * logicFps);
        trace.Add(new("schedule_timer", item.ObjectId, item.EventId, HandleId: timer.HandleId,
            Kind: timer.Kind, DelaySteps: timer.DelaySteps));
        return item with { Timers = Array.AsReadOnly(new[] { timer }) };
    }

    public EventRuntimeTransition Transition(int eventId, int newState)
    {
        if (newState is not (Running or WindowClosed)) throw new ArgumentOutOfRangeException(nameof(newState));
        int index = Enumerable.Range(0, events.Count).Single(i => events[i].EventId == eventId);
        events[index] = events[index] with { State = newState };
        return new(events[index]);
    }

    public EventRuntimeReport State(IEnumerable<int>? eventIds = null)
    {
        var selected = eventIds?.ToHashSet();
        return new("state", events.Where(item => selected == null || selected.Contains(item.EventId)).ToArray());
    }
}
