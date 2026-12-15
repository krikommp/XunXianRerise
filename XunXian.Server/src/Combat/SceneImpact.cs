namespace Server;

public sealed record ImpactResult(int Health,ulong? Recipient,int Drops);

public sealed partial class World
{
    internal ulong? OnlineGeneration(ulong id) => actors.TryGetValue(id,out var a) && a.Online ? a.Generation : null;
}

public sealed partial class SceneRefreshObjects
{
    internal HashSet<ushort> VisibleNpcs(NpcFreePosition observer,ushort radius)
    {
        var result=new HashSet<ushort>();
        foreach(var npc in present.Values)
        {
            if(npc.Id>ushort.MaxValue || LiveNpc((ushort)npc.Id)==null) continue;
            double dx=npc.Placement.Point.X-observer.X, dz=npc.Placement.Point.Z-observer.Z;
            if(dx*dx+dz*dz<=(double)radius*radius) result.Add((ushort)npc.Id);
        }
        return result;
    }

    internal SceneNpc? LiveNpc(ushort id) => removals.ContainsKey(id) || dead.Contains(id) ? null : present.GetValueOrDefault(id);
}

// Direct player impacts after damage calculation. Selection precedes the strict reward range test.
public sealed partial class SavedScene
{
    internal (double X,double Y,double Z) PositionForCast(SceneMember member)
    {
        Check(member);
        return world.ScenePosition(member);
    }

    internal HashSet<ushort> VisibleNpcs(SceneMember member)
    {
        Check(member);
        return Refresh.VisibleNpcs(world.LootPosition(member),Template.VisibilityRadius);
    }

    private sealed class Fight(int health)
    {
        internal int Health=health;
        internal ulong? First;
        internal readonly Dictionary<(ulong Id,ulong Generation),long> Hate=[];
    }
    private readonly Dictionary<ushort,Fight> fights=[];

    internal ImpactResult StrikeImpact(SceneMember source,ushort target,Strike strike,double now,SceneRules rules,DropRoll roll)
    {
        var stats=AttackStats.Read(Snapshot(source),rules);
        var npc=Refresh.LiveNpc(target) ?? throw new InvalidOperationException("npc_unavailable");
        var defenses=new NpcDefinitions(rules.Catalog).Defenses(npc.Definition.Template);
        return DirectImpact(source,target,SkillDamage.Calculate(strike,stats,defenses),now,rules.Catalog,roll);
    }

    internal ImpactResult DirectImpact(SceneMember source,ushort target,int damage,double now,ResourceCatalog catalog,DropRoll roll)
    {
        Check(source);
        ArgumentOutOfRangeException.ThrowIfNegative(damage);
        var npc=Refresh.LiveNpc(target) ?? throw new InvalidOperationException("npc_unavailable");
        var definitions=new NpcDefinitions(catalog);
        if(!fights.TryGetValue(target,out var fight)) fights[target]=fight=new(definitions.MaxHealth(npc.Definition.Template));
        if(damage<fight.Health)
        {
            if(damage>0)
            {
                fight.First??=source.Id;
                var key=(source.Id,source.Generation);
                fight.Hate[key]=fight.Hate.GetValueOrDefault(key)+damage;
                fight.Health-=damage;
            }
            return new(fight.Health,null,0);
        }
        var winner=source;
        if(fight.First is ulong first)
        {
            if(world.OnlineGeneration(first) is ulong generation) winner=new(first,generation,this);
            else foreach(var key in fight.Hate.OrderByDescending(p=>p.Value).Select(p=>p.Key))
                if(world.Active(key.Id,key.Generation)) { winner=new(key.Id,key.Generation,this); break; }
        }
        var range=definitions.LootRange(Snapshot(winner),npc.Definition.Template);
        var player=world.LootPosition(winner);
        var point=npc.Placement.Point;
        float gap=(float)double.Hypot(player.X-point.X,player.Z-point.Z)-range.PlayerRadius-range.TargetRadius;
        var lifetime=WorldDefines.Lifetime(catalog);
        int count=0;
        if(gap<WorldDefines.RewardDistance(catalog))
            count=(Refresh.Defeat(target,now,lifetime,winner.Id,roll) ?? throw new InvalidOperationException("npc_unavailable")).Length;
        else Refresh.RegisterDeath(target,now,NpcRemains.Empty,lifetime);
        fights.Remove(target);
        return new(0,count==0?null:winner.Id,count);
    }
}
