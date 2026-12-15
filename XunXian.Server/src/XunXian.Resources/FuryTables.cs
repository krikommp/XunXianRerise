namespace Server;

public sealed class FuryTables(ResourceCatalog catalog)
{
    private readonly Dictionary<int,ILookup<int,ScheduleRow>> tables = [];
    private readonly List<(string Member,int Line)> skipped = [];
    public IReadOnlyList<(string Member,int Line)> Skipped => skipped;

    public IReadOnlyList<string>? Row(int table,int key)
    {
        if (!tables.TryGetValue(table,out var rows))
        {
            var registration = catalog.SingleRegistration(table);
            if (registration.KeyColumn != (table is 192 or 41 or 33 ? 0 : 1) || registration.FirstRecord!=1)
                throw new InvalidDataException($"unexpected fury registration {table}");
            rows = catalog.ReadScheduleRows(registration,(file,line)=>skipped.Add((file,line))).ToLookup(r=>r.EventId);
            tables.Add(table,rows);
        }
        var matches = rows[key].Take(2).ToArray();
        if (matches.Length>1) throw new InvalidDataException($"ambiguous fury row {table}/{key}");
        return matches.SingleOrDefault()?.Cells;
    }
}
