using XunXian.Protocol;

namespace Server;

// One clock per entry. The owner commits each change before advancing the corresponding deadline.
public sealed class RageClock
{
    public long? Period { get; private set; }
    public double? FuryTick { get; private set; }
    private double interval;
    private int gain;

    public void StartFury(double firstTick, double intervalSeconds, int amount)
    {
        if (!double.IsFinite(firstTick) || !double.IsFinite(intervalSeconds) || intervalSeconds <= 0)
            throw new ArgumentOutOfRangeException(nameof(intervalSeconds));
        FuryTick = firstTick;
        interval = intervalSeconds;
        gain = amount;
    }

    public bool Poll(double now, ushort actor, int career, bool fighting, double sealUntil, Func<long,bool> change)
    {
        if (career is not (1 or 2)) return true;
        if (!double.IsFinite(now) || now < 0) throw new ArgumentOutOfRangeException(nameof(now));
        long frame = checked((long)(now / (WorldClock.StepMs / 1000.0)));
        long period = checked(frame + actor) / (3000 / WorldClock.StepMs);
        if (Period is long previous && period > previous && !fighting && !change(-5L * (period - previous)))
            return false;
        Period = period;
        while (FuryTick is double tick && tick <= Math.Min(now,sealUntil))
        {
            double next = tick + interval;
            if (next <= tick) throw new InvalidOperationException("fury interval below clock precision");
            if (!change(gain)) return false;
            FuryTick = next;
        }
        if (FuryTick > sealUntil) FuryTick = null;
        return true;
    }
}

public sealed record RageChange(byte[] Save, PlayerAttribute? Attribute, ActorRatio? Broadcast)
{
    // Null means retry the same deadline when capacity is available.
    public static RageChange? Apply(byte[] save, ushort actor, long delta, int availablePackets)
    {
        var attrs = SaveDocument.Parse(save).Cells(10);
        if (attrs.GetValueOrDefault(33) != 2 || attrs.GetValueOrDefault(7) <= 0) return new(save,null,null);
        if (!attrs.TryGetValue(14,out int cap)) throw new InvalidDataException("world:MissingRageLimit");
        int before = attrs.GetValueOrDefault(9);
        int after = (int)(Math.Clamp(delta, -(long)before, Math.Max(0L,cap) - before) + before);
        if (before == after) return new(save,null,null);
        if (availablePackets < 2) return null;
        var updated = SavedPlayerState.UpdateAttributes(save,new Dictionary<int,int>{{9,after}});
        ushort ratio = (ushort)(after * 100L / Math.Max(1,cap));
        return new(updated,new PlayerAttribute(9,after),new ActorRatio(actor,10,ratio));
    }
}
