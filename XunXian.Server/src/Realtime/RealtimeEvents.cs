using System.Text.Json;

namespace Server;

internal sealed class RealtimeEvents
{
    private readonly ResidentEventWatch watch;
    private readonly WorldEventReload table;
    private static DateTime CivilNow() => DateTime.SpecifyKind(DateTime.Now, DateTimeKind.Unspecified);

    private RealtimeEvents(string root)
    {
        table = new WorldEventReload(root);
        string path = ResourceCatalog.MemberPath(Path.GetFullPath(root), "world_event.txt");
        watch = new(table, path, 60000 / WorldClock.StepMs, CivilNow());
    }

    public static RealtimeEvents? FromEnvironment() =>
        Environment.GetEnvironmentVariable("XX_EVENT_ROOT") is { Length: > 0 } root ? new(root) : null;

    public void Advance(Frame frame)
    {
        if (frame.Steps != 0 && frame.TotalSteps >= watch.NextCheckStep)
            watch.Advance(frame, CivilNow());
    }

    public string Status() => "OK " + JsonSerializer.Serialize(new
    {
        watch.Checks, watch.NextCheckStep, watch.LastCheck.WorldStep, watch.LastCheck.Reload.State,
        table.Mtime, table.ObservedMtime, Records = table.Active.OrderedRows.Count
    });
}
