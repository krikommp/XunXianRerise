namespace Server;

public sealed partial class SceneRefreshObjects
{
    private readonly Dictionary<int,SceneNpc> present = [];
    private readonly Dictionary<int,(double Deadline,SceneNpc Previous)> pending = [];
    private readonly HashSet<int> dead = [];

    internal bool Contains(int id) => present.ContainsKey(id);

    public bool ScheduleRespawn(int id,double deathTime,bool summon=false)
    {
        if (!double.IsFinite(deathTime)) throw new ArgumentOutOfRangeException(nameof(deathTime));
        if (!present.TryGetValue(id,out var npc) || summon || npc.RespawnSeconds<=0 || !dead.Add(id)) return false;
        pending.Add(id,(deathTime+npc.RespawnSeconds,npc));
        return true;
    }

    public bool RemoveNpc(int id)
    {
        if (!present.Remove(id,out var npc)) return false;
        dead.Remove(id);
        removals.Remove(id);
        drops.Remove(id);
        var cell=npc.Placement.Point.Cell;
        if (--counts[cell]==0) counts.Remove(cell);
        return true;
    }

    public SceneNpc[] RespawnDue(double now,IEnumerable<NpcFreePosition> players,
        Func<RefreshPlacement,NpcFreePosition,RefreshPlacement?> groundSegment)
    {
        if (!double.IsFinite(now)) throw new ArgumentOutOfRangeException(nameof(now));
        if (pending.Count==0 || next>ushort.MaxValue) return [];
        var members=players.GroupBy(p=>p.Cell).ToDictionary(g=>g.Key,g=>g.Count());
        int Occupied(NpcFreeCell cell)=>counts.GetValueOrDefault(cell)+members.GetValueOrDefault(cell);
        List<SceneNpc> spawned=[];
        foreach (var (old,(deadline,previous)) in pending.ToArray())
        {
            if (now<deadline || next>ushort.MaxValue) continue;
            var origin=completed[previous.Source];
            var placement=origin.Placement;
            var cell=placement.Point.Cell;
            if (Occupied(cell)>0)
            {
                foreach (var candidate in NpcFreePoint.SearchCells(cell.X,cell.Z))
                {
                    int count=Occupied(candidate);
                    if (count>=4) continue;
                    if (groundSegment(origin.Placement,NpcFreePoint.Candidate(candidate,count)) is not {} hit) continue;
                    placement=hit;
                    break;
                }
            }
            var npc=origin with {Id=next++,Generation=previous.Generation+1,Placement=placement};
            present.Add(npc.Id,npc);
            var target=placement.Point.Cell;
            counts[target]=counts.GetValueOrDefault(target)+1;
            pending.Remove(old);
            spawned.Add(npc);
        }
        return spawned.ToArray();
    }
}
