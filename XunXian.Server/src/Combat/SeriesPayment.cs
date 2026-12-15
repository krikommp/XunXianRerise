namespace Server;

public sealed partial class SavedScene
{
    internal string PaySeries(SceneMember member,ulong revision,ulong operation,int skill,ushort target,
        Func<double> time,SceneRules rules,Func<Series> load,Dictionary<SceneMember,SeriesCast> casts)
    {
        Check(member);
        SeriesCast? prepared=null;
        double now=0;
        ushort group=0;
        uint cooldown=0;
        byte[] Pay(byte[] save)
        {
            now=time();
            var series=load();
            if(!series.Skills.TryGetValue(skill,out var profile)) throw new InvalidDataException("skill_unavailable");
            group=checked((ushort)profile.CooldownGroup);
            cooldown=checked((uint)profile.Cooldown);
            ExpireCooldowns(member,now,int.MaxValue);
            if(member.Cooldowns.Contains(group)) throw new InvalidDataException("cooldown");
            if(casts.ContainsKey(member)) throw new InvalidDataException("cast_busy");
            var npc=Refresh.LiveNpc(target) ?? throw new InvalidDataException("npc_unavailable");
            var pos=PositionForCast(member);
            if(double.Hypot(pos.X-npc.Placement.Point.X,pos.Z-npc.Placement.Point.Z)>profile.Reach)
                throw new InvalidDataException("out_of_range");
            var tables=new FuryTables(rules.Catalog);
            if(!series.Eligible(skill,save,new FuryEligibility(rules.Recovery.Levels,tables.Row)))
                throw new InvalidDataException("skill_unavailable");
            int rank=SavedSkills.ReadPlayerSkills(save)[skill];
            int cost=rank==1?profile.Cost:profile.HigherRanks[rank-2].Cost;
            int balance=SaveDocument.Parse(save).Cells(10).GetValueOrDefault(profile.Resource);
            if(cost<0 || balance<cost) throw new InvalidDataException("insufficient_resource");
            prepared=new(series,skill,npc,now,automatic:true);
            return cost==0 ? save : SavedPlayerState.UpdateAttributes(save,new Dictionary<int,int>{{profile.Resource,balance-cost}});
        }
        var result=world.EditSave(member.Id,member.Generation,revision,operation,$"cast {skill} {target}",appendDelta:Pay);
        if(prepared!=null && result.StartsWith("OK ",StringComparison.Ordinal))
        {
            member.Cooldowns.Announce(group,cooldown,now,now,3,out _);
            casts.Add(member,prepared);
        }
        return result;
    }
}
