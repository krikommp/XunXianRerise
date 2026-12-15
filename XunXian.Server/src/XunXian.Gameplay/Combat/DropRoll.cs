namespace Server;

// field_combat.DropTables uses inclusive pool thresholds but exclusive derivation thresholds.
internal sealed class DropRoll(DropTables tables, Func<int,int> draw)
{
    private int Range(int low,int high) => low==high ? low : low+draw(checked(high-low+1));

    private int Derive(int item)
    {
        var options=tables.Choices(item);
        if(options==null) return item;
        int sample=draw(1_000_000);
        foreach(var option in options)
        {
            if(sample<option.Weight) return option.Replacement==0 ? item : option.Replacement;
            sample-=option.Weight;
        }
        return item;
    }

    private int Pick(ItemPool pool)
    {
        int sample=draw(1_000_000);
        foreach(var entry in pool.Entries)
        {
            sample-=entry.Weight;
            if(sample>0) continue;
            int item=entry.Value;
            if(entry.Kind==2)
            {
                var members=tables.Members(item);
                if(members.Length==0) return 0;
                item=members[draw(members.Length)];
            }
            else if(entry.Kind!=1) return 0;
            return item==0 ? 0 : Derive(item);
        }
        return 0;
    }

    internal LootItem[] Roll(int template)
    {
        var profile=tables.Profile(template);
        List<LootItem> result=[];
        foreach(var group in profile.Pools)
        {
            int[] keys=group[0]==0 ? group[1..] : [group[draw(group.Length)]];
            foreach(int key in keys)
            {
                var pool=tables.Pool(key);
                int attempts=Range(pool.Minimum,pool.Maximum);
                for(int i=0;i<attempts;i++)
                {
                    int item=Pick(pool);
                    if(item==0) continue;
                    int limit=tables.Limit(item);
                    int index=result.FindIndex(x=>x.Template==item && x.Count<limit);
                    if(index<0) result.Add(new(item,1));
                    else result[index]=new(item,result[index].Count+1);
                }
            }
        }
        if(profile.Chance!=0 && draw(100)<profile.Chance)
        {
            int coins=Range(profile.Minimum,profile.Maximum);
            if(coins!=0) result.Add(new(LootItem.Money,coins));
        }
        return result.ToArray();
    }
}
