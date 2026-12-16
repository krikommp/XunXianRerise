namespace Server;

internal sealed record DropProfile(int[][] Pools,int Chance,int Minimum,int Maximum);
internal sealed record PoolEntry(int Kind,int Value,int Weight);
internal sealed record ItemPool(int Minimum,int Maximum,List<PoolEntry> Entries);
internal sealed record Derivation(int Weight,int Replacement);

// field_combat.Sentry and DropTables. Only project fields used by the loot flow.
internal sealed class DropTables(ResourceCatalog catalog)
{
    private readonly Dictionary<int,ILookup<int,ScheduleRow>> tables=[];
    private Dictionary<int,int[]>? classes;
    private ILookup<int,ScheduleRow> Table(int id)
    {
        if (!tables.TryGetValue(id,out var rows))
        {
            var reg=catalog.SingleRegistration(id);
            rows=catalog.ReadScheduleRows(reg,(_,_)=>{}).ToLookup(r=>r.EventId);
            tables.Add(id,rows);
        }
        return rows;
    }
    private IReadOnlyList<string> Row(int table,int key)
    {
        var rows = Table(table)[key].Take(2).ToArray();
        return rows.Length switch
        {
            1 => rows[0].Cells,
            0 => throw new InvalidDataException($"missing drop row {table}/{key}"),
            _ => throw new InvalidDataException($"duplicate drop row {table}/{key}")
        };
    }
    private static int Number(string value) => KeyIndex.Decimal(value) ?? throw new InvalidDataException("invalid drop number");
    private static int[] Vector(string value) => value.Split('*').Select(Number).ToArray();
    internal DropProfile Profile(int template)
    {
        var row=Row(82,template);
        if (row.Count<20) throw new InvalidDataException("short NPC drop row");
        int Coin(int column)=>row[column]=="" ? 0 : Number(row[column]);
        return new(row.Skip(18).Take(2).Where(s=>s.Length!=0).Select(Vector).ToArray(),Coin(15),Coin(16),Coin(17));
    }
    internal ItemPool Pool(int key)
    {
        var row=Row(49,key);
        if(row.Count<4) throw new InvalidDataException("short pool row");
        List<PoolEntry> entries=[];
        for(int i=4;i<Math.Min(row.Count-2,34) && row[i]!="";i+=3)
            entries.Add(new(Number(row[i]),Number(row[i+1]),Number(row[i+2])));
        return new(Number(row[2]),Number(row[3]),entries);
    }
    internal int[] Members(int category)
    {
        classes ??= catalog.ReadScheduleRows(TableIds.Item,0,1)
            .Where(r=>r.Cells.Count>3 && r.Cells[3] is not ("" or "0"))
            .GroupBy(r=>Number(r.Cells[3])).ToDictionary(g=>g.Key,g=>g.Select(r=>r.EventId).ToArray());
        return classes.GetValueOrDefault(category) ?? [];
    }
    internal int Limit(int template)
    {
        var raw=Row(TableIds.Item,template).ElementAtOrDefault(ItemColumns.StackLimit);
        return string.IsNullOrEmpty(raw)?1:Number(raw);
    }
    internal IEnumerable<Derivation>? Choices(int template)
    {
        if(!Table(56).Contains(template)) return null;
        var row=Row(56,template);
        var group=Number(row.ElementAtOrDefault(2) ?? throw new InvalidDataException($"short drop row 56/{template}"));
        var values=Vector(Row(57,group).ElementAtOrDefault(2) ?? throw new InvalidDataException($"short drop row 57/{group}"));
        return Pairs();
        IEnumerable<Derivation> Pairs()
        {
            for(int i=0;i+1<values.Length;i+=2)
            {
                var raw=row.ElementAtOrDefault(2+values[i+1]) ?? throw new InvalidDataException("invalid derive index");
                yield return new(values[i],raw=="" ? template : Number(raw));
            }
        }
    }
}
