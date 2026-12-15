namespace Server;

public enum NpcRemains { Empty, Loot, Immediate }
public sealed record NpcTick(int Removed, SceneNpc[] Spawned);

public sealed partial class SceneRefreshObjects
{
    private sealed record Remains(double Death, double Deadline, NpcRemains Kind, float EmptySeconds);
    private readonly Dictionary<int,Remains> removals = [];

    public bool ClearDrop(int id,double now)
    {
        if (!double.IsFinite(now)) throw new ArgumentOutOfRangeException(nameof(now));
        if (!removals.TryGetValue(id,out var entry) || entry.Kind!=NpcRemains.Loot || now<entry.Death) return false;
        drops.Remove(id);
        removals[id]=entry with {Kind=NpcRemains.Empty,Deadline=now+entry.EmptySeconds};
        return true;
    }

    public bool RegisterDeath(int id, double now, NpcRemains remains, NpcLifetime lifetime, bool summon=false)
    {
        if (!double.IsFinite(now)) throw new ArgumentOutOfRangeException(nameof(now));
        if (!present.ContainsKey(id) || dead.Contains(id) || removals.ContainsKey(id)) return false;
        double delay = remains switch
        {
            NpcRemains.Empty => lifetime.EmptySeconds,
            NpcRemains.Loot => lifetime.LootSeconds,
            NpcRemains.Immediate => 0,
            _ => throw new ArgumentOutOfRangeException(nameof(remains))
        };
        removals.Add(id,new(now,now+delay,remains,lifetime.EmptySeconds));
        ScheduleRespawn(id,now,summon);
        return true;
    }

    internal int RemoveDue(double now)
    {
        int count=0;
        foreach (var pair in removals.Where(p=>p.Value.Deadline<=now).ToArray())
            if (RemoveNpc(pair.Key)) count++;
        return count;
    }
}

public sealed partial class SavedScene
{
    public NpcTick TickNpcs(double now)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        if (navigation==null) throw new InvalidOperationException("navigation not attached");
        if (!double.IsFinite(now)) throw new ArgumentOutOfRangeException(nameof(now));
        return new(Refresh.RemoveDue(now),RespawnDue(now));
    }
}
