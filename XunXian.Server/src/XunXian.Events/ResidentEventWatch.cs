namespace Server;

public sealed record EventCheck(ulong WorldStep, EventReloadResult Reload, EventRuntimeReport? Runtime);

// Driven explicitly by the owning world's clock. No filesystem watcher or background thread.
public sealed class ResidentEventWatch
{
    private readonly WorldEventReload table;
    private readonly string path;
    private readonly ulong interval;
    private readonly WorldEventRuntime runtime = new();
    public ulong Checks { get; private set; }
    public ulong NextCheckStep { get; private set; }
    public EventCheck LastCheck { get; private set; }

    public ResidentEventWatch(WorldEventReload table, string path, ulong intervalSteps, DateTime at)
    {
        ArgumentOutOfRangeException.ThrowIfZero(intervalSteps);
        this.table = table;
        this.path = path;
        interval = intervalSteps;
        LastCheck = CheckAt(0, at);
    }

    private EventCheck CheckAt(ulong step, DateTime at)
    {
        if (at.Kind != DateTimeKind.Unspecified) throw new ArgumentException("Expected civil time", nameof(at));
        ulong next = checked(step + interval);
        var result = table.Check(path);
        var changes = Checks == 0 ? runtime.Initialize(table.Active, at) :
            result.State == "replaced" ? runtime.Reconcile(table.Active, at) : null;
        Checks++;
        NextCheckStep = next;
        return new(step, result, changes);
    }

    public EventCheck? Advance(Frame frame, DateTime at)
    {
        if (frame.Steps == 0 || frame.TotalSteps < NextCheckStep) return null;
        return LastCheck = CheckAt(NextCheckStep, at);
    }
}
