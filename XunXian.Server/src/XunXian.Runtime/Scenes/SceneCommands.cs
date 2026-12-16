namespace Server;

internal sealed class SceneCommands
{
    private readonly SavedScene scene;
    private readonly ResourceCatalog catalog;
    private readonly RefreshMarkers markers;
    private NpcLifetime? lifetime;
    private double clock;
    private DropRoll? roll;

    private double Time(string raw)
    {
        var now=double.Parse(raw,System.Globalization.NumberStyles.Float,System.Globalization.CultureInfo.InvariantCulture);
        if (!double.IsFinite(now) || now<clock) throw new ArgumentException("invalid scene time");
        return now;
    }

    private readonly SceneRules activeRules;
    internal SceneCommands(SavedScene scene,SceneRules resources,string map)
    {
        this.scene=scene;
        activeRules=resources;
        catalog=resources.Catalog;
        string root=Path.GetFullPath(map);
        markers=new RefreshMarkers(File.ReadAllText(ResourceCatalog.MemberPath(root,"mark.xml")));
        scene.AttachNavigation(SceneNavigation.Load(Path.Combine(root,"area")));
    }

    private static int[] Draws(string input) => input=="-" ? [] : input.Split(',').Select(int.Parse).ToArray();

    internal string Impact(SceneMember source,ushort target,int damage,string timestamp,SceneRules rules,Strike? strike=null)
    {
        var now=Time(timestamp);
        roll ??= new(new DropTables(catalog),System.Security.Cryptography.RandomNumberGenerator.GetInt32);
        var hit=strike is {} attack ? scene.StrikeImpact(source,target,attack,now,rules,roll)
            : scene.DirectImpact(source,target,damage,now,catalog,roll);
        clock=now;
        return $"OK {hit.Health} {hit.Recipient ?? 0} {hit.Drops}";
    }

    private Series? series;
    private readonly Dictionary<SceneMember,SeriesCast> casts=[];

    internal string CastSeries(SceneMember member,ulong revision,ulong operation,int skill,ushort target,string timestamp,SceneRules rules)
    {
        double now=clock;
        var result=scene.PaySeries(member,revision,operation,skill,target,()=>now=Time(timestamp),rules,
            ()=>series ??= Series.Load(catalog),casts);
        if(result.StartsWith("OK ",StringComparison.Ordinal)) clock=now;
        return result;
    }

    internal string BeginSeries(SceneMember member,int skill,ushort target,string timestamp)
    {
        double now=Time(timestamp);
        if(casts.ContainsKey(member)) return "ERR cast_busy";
        var npc=scene.Refresh.LiveNpc(target);
        if(npc==null) return "ERR npc_unavailable";
        series ??= Series.Load(catalog);
        int rank=SavedSkills.ReadPlayerSkills(scene.Snapshot(member)).GetValueOrDefault(skill);
        if(!series.Skills.TryGetValue(skill,out var profile) || rank<1 || rank>profile.HigherRanks.Count+1) return "ERR skill_unavailable";
        casts.Add(member,new(series,skill,npc,now));
        clock=now;
        return "OK";
    }

    internal string PollSeries(SceneMember member,string timestamp,string visible,SceneRules rules)
    {
        var now=Time(timestamp);
        if(!casts.TryGetValue(member,out var cast)) return "ERR no_cast";
        if(cast.Automatic) return "ERR automatic_cast";
        var targets=Draws(visible).Select(id=>checked((ushort)id)).ToHashSet();
        roll ??= new(new DropTables(catalog),System.Security.Cryptography.RandomNumberGenerator.GetInt32);
        var impacts=cast.Settle(scene,member,now,targets,rules,roll,()=>System.Security.Cryptography.RandomNumberGenerator.GetInt32(100,120));
        clock=now;
        bool finished=cast.Complete && now>=cast.EndAt;
        if(finished) casts.Remove(member);
        return $"OK {impacts.Length} {(finished?"done":"pending")}";
    }

    internal void Release(SceneMember member)
    {
        casts.Remove(member);
        scene.Refresh.ReleaseLoot(member.Id,clock);
    }

    internal string Collect(SceneMember member,ulong revision,ulong operation,ushort target,string timestamp,long unix,int slots)
    {
        double now=Time(timestamp);
        var receipt=scene.CollectLoot(member,revision,operation,target,now,unix,null,slots,catalog);
        clock=now;
        return receipt.Result.StartsWith("OK ",StringComparison.Ordinal) ? $"{receipt.Result} {receipt.Messages.Length}" : receipt.Result;
    }

    internal string Run(string[] words)
    {
        switch(words)
        {
            case ["npc-defeat",var victim,var stamp,var recipient]:
                var instant=Time(stamp);
                roll ??= new(new DropTables(catalog),System.Security.Cryptography.RandomNumberGenerator.GetInt32);
                var drops=scene.Refresh.Defeat(ushort.Parse(victim),instant,lifetime ??= WorldDefines.Lifetime(catalog),ulong.Parse(recipient),roll);
                if (drops==null) return "ERR npc_unavailable";
                clock=instant;
                return $"OK {drops.Length}";
            case ["npc-loot",var source,var time,var owner,var rewards]:
                var items=rewards.Split(',').Select(pair=>pair.Split('*') is [var item,var quantity]
                    ? new LootItem(ushort.Parse(item),int.Parse(quantity)) : throw new FormatException()).ToArray();
                var died=Time(time);
                if (!scene.Refresh.RegisterLootDeath(ushort.Parse(source),died,lifetime ??= WorldDefines.Lifetime(catalog),ulong.Parse(owner),items))
                    return "ERR npc_unavailable";
                clock=died;
                return "OK";
            case ["npc-death",var target,var at,"empty" or "loot" or "immediate"]:
                var remains=words[3] switch {"loot"=>NpcRemains.Loot,"empty"=>NpcRemains.Empty,_=>NpcRemains.Immediate};
                var death=Time(at);
                if (!scene.Refresh.RegisterDeath(int.Parse(target),death,remains,lifetime ??= WorldDefines.Lifetime(catalog)))
                    return "ERR npc_unavailable";
                clock=death;
                return "OK";
            case ["npc-drop-cleared",var corpse,var collectedAt]:
                var collected=Time(collectedAt);
                if (!scene.Refresh.ClearDrop(int.Parse(corpse),collected)) return "ERR drop_unavailable";
                clock=collected;
                return "OK";
            case ["npc-tick",var timestamp]:
                var now=Time(timestamp);
                int contacts=0;
                foreach(var (member,cast) in casts.Where(pair=>pair.Value.Automatic).ToArray())
                {
                    roll ??= new(new DropTables(catalog),System.Security.Cryptography.RandomNumberGenerator.GetInt32);
                    contacts+=cast.Settle(scene,member,now,scene.VisibleNpcs(member),activeRules,roll,
                        ()=>System.Security.Cryptography.RandomNumberGenerator.GetInt32(100,120)).Length;
                    if(cast.Complete && now>=cast.EndAt) casts.Remove(member);
                }
                var tick=scene.TickNpcs(now);
                clock=now;
                return $"OK {tick.Removed} {tick.Spawned.Length}" + (contacts==0 ? "" : $" hits={contacts}");
            case ["refresh-area",var areaId,var seed]:
                var report=scene.FirstRefresh(catalog,markers,int.Parse(areaId),long.Parse(seed));
                if(report.Status!="ok") return "ERR "+report.Status;
                var states=report.Npcs.Select(n=>n.State).Concat(report.Stills.Select(s=>s.State)).ToArray();
                return $"OK {report.Npcs.Count(n=>n.State=="initialized")} {report.Stills.Count(s=>s.State=="initialized")} {states.Count(s=>s=="already_initialized")} {states.Count(s=>s is not ("already_initialized" or "initialized"))}";
            case ["refresh-npcs",var area,var candidates,var points]:
                int id=int.Parse(area);
                var (batch,results)=scene.RefreshNpcs(catalog,markers,id,Draws(candidates),Draws(points));
                if(batch.Status!="ok") return "ERR "+batch.Status;
                int created=results.Count(s=>s.State=="initialized");
                int repeated=results.Count(s=>s.State=="already_initialized");
                return $"OK {created} {repeated} {results.Length-created-repeated} {scene.Refresh.Query(id).Length}";
            case ["refresh-still",var region,var key]:
                var spawn=scene.RefreshStill(catalog,markers,int.Parse(region),int.Parse(key));
                return spawn.Object is {} obj ? $"OK {spawn.State} {obj.Id} {obj.Template} {obj.Door?.Status ?? "none"}" : "ERR "+spawn.State;
            case ["door",var name,"get" or "open" or "close"]:
                try
                {
                    var door=scene.Door(name,words[2] switch { "open"=>false,"close"=>true,_=>(bool?)null });
                    return $"OK {door.MeshId} {(door.Open?"open":"closed")}";
                }
                catch(KeyNotFoundException) { return "ERR door_unresolved"; }
            default: return "ERR malformed";
        }
    }
}
