namespace Server;

public readonly record struct Frame(string State, uint? Tick, uint Entries, uint Steps,
    ulong TotalEntries, ulong TotalSteps);

public sealed class WorldClock
{
    public const uint StepMs = 40;
    private uint? tick;
    private ulong totalEntries, totalSteps;

    public Frame Advance(uint now, bool stopped, bool paused, uint? first, uint? cap)
    {
        if (stopped) return new("stopped", tick, 0, 0, totalEntries, totalSteps);

        bool initial = tick is null;
        tick ??= first ?? now;
        int elapsed = unchecked((int)(now - tick.Value));
        uint entries = (uint)Math.Max(0, elapsed) / StepMs;
        string state;
        if (elapsed > 1000)
        {
            tick = unchecked(now + StepMs);
            entries = 1;
            state = "clock_resynchronized";
        }
        else if (entries > 10)
        {
            tick = cap ?? now;
            entries = 11;
            state = "catchup_capped";
        }
        else if (entries > 0)
        {
            tick = unchecked(tick.Value + entries * StepMs);
            state = "advanced";
        }
        else state = initial ? "clock_initialized" : "waiting";

        // Pausing consumes the elapsed frames without advancing the simulation.
        uint steps = paused ? 0 : entries;
        totalEntries += entries;
        totalSteps += steps;
        return new(state, tick, entries, steps, totalEntries, totalSteps);
    }
}
