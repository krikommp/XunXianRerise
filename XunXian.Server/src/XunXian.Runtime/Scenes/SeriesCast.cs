namespace Server;

internal readonly record struct SeriesContact(SeriesStageRelease Release, SeriesStage Stage, SceneNpc Target);

// One already-started cast. The caller supplies the current visible hostile set on every poll.
internal sealed class SeriesCast(Series series,int skill,SceneNpc locked,double start,bool automatic=false)
{
    internal bool Automatic => automatic;
    private readonly List<SeriesStageRelease> flying=[];
    internal ImpactResult[] Settle(SavedScene scene,SceneMember member,double now,
        IReadOnlySet<ushort> visible,SceneRules rules,DropRoll roll,Func<int> luck)
    {
        var caster=scene.PositionForCast(member);
        var targets=visible.Select(id=>scene.Refresh.LiveNpc(id)).OfType<SceneNpc>().ToDictionary(n=>n.Id);
        var defs=new NpcDefinitions(rules.Catalog);
        var contacts=Poll(now,caster,targets,n=>defs.Radius(n.Definition.Template));
        if(contacts.Length==0) return [];
        var save=scene.Snapshot(member);
        int rank=SavedSkills.ReadPlayerSkills(save).GetValueOrDefault(skill);
        if(rank<1 || rank>Profile.HigherRanks.Count+1) return [];
        int flat=rank==1 ? Profile.Damage : Profile.HigherRanks[rank-2].Damage;
        var stats=AttackStats.Read(save,rules);
        List<ImpactResult> results=[];
        int currentStage=0;
        foreach(var contact in contacts)
        {
            // A lethal primary hit must not cancel other targets already selected for this release.
            if(currentStage!=contact.Release.Stage)
            {
                if(scene.Refresh.LiveNpc(checked((ushort)locked.Id))?.Generation!=locked.Generation) break;
                currentStage=contact.Release.Stage;
            }
            var id=checked((ushort)contact.Target.Id);
            if(scene.Refresh.LiveNpc(id)?.Generation!=contact.Target.Generation) continue;
            var stage=contact.Stage;
            var defenses=defs.Defenses(contact.Target.Definition.Template);
            ushort sample=checked((ushort)luck());
            long damage=0;
            if(stage.Physical>0) damage=SkillDamage.Calculate(new(false,checked((uint)flat),checked((ushort)stage.Physical),sample),stats,defenses);
            if(stage.Spell>0) damage+=SkillDamage.Calculate(new(true,checked((uint)(stage.Physical>0?stage.SpellBase:flat)),checked((ushort)stage.Spell),sample,checked((ushort)Profile.SpellScaling)),stats,defenses);
            results.Add(scene.DirectImpact(member,id,(int)Math.Min(damage,int.MaxValue),contact.Release.At,rules.Catalog,roll));
        }
        return results.ToArray();
    }
    private int released;
    internal SeriesSkill Profile => series.Skills[skill];
    internal int Skill => skill;
    internal double? EndAt { get; private set; }
    internal bool Complete => EndAt.HasValue && flying.Count==0;

    internal SeriesContact[] Poll(double now,(double X,double Y,double Z) caster,
        IReadOnlyDictionary<int,SceneNpc> visible,Func<SceneNpc,float> radius)
    {
        if (Complete) return [];
        if (!visible.TryGetValue(locked.Id,out var target) || target.Generation!=locked.Generation)
        {
            flying.Clear();
            EndAt=now;
            return [];
        }
        var stages=series.Stages[skill];
        var p=target.Placement;
        var position=(p.Point.X,p.Height,p.Point.Z);
        if (!EndAt.HasValue)
        {
            while(released<stages.Length && now>=start+stages[released].Release)
            {
                var stage=stages[released++];
                float distance=(float)double.Hypot(caster.X-p.Point.X,caster.Z-p.Point.Z);
                double travel=stage.Speed==0 ? 0 : Math.Max(1,Math.Truncate(distance/stage.Speed))*(WorldClock.StepMs/1000d);
                flying.Add(new(skill,released,target.Id,target.Generation,stage.AtTarget?position:caster,now+travel+stage.Delay));
            }
            if(released==stages.Length) EndAt=start+series.Skills[skill].RepeatDelay;
        }
        List<SeriesContact> hits=[];
        foreach(var unit in flying.Where(x=>x.At<=now).OrderBy(x=>x.At).ToArray())
        {
            flying.Remove(unit);
            var stage=stages[unit.Stage-1];
            (double X,double Y,double Z) origin=stage.Speed!=0 ? position : unit.Position;
            bool Inside(SceneNpc n)=>double.Hypot(origin.X-n.Placement.Point.X,origin.Z-n.Placement.Point.Z)<=stage.Radius+radius(n);
            if(stage.Limit<=0 || stage.Radius!=0 && !Inside(target)) continue;
            hits.Add(new(unit,stage,target));
            if(stage.Limit>1)
                foreach(var other in visible.Values.Where(n=>n.Id!=target.Id && Inside(n)).OrderBy(n=>n.Id).Take(stage.Limit-1))
                    hits.Add(new(unit,stage,other));
        }
        return hits.ToArray();
    }
}
