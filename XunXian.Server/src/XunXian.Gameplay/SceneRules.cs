namespace Server;

internal sealed class SceneRules
{
    private readonly ResourceCatalog catalog;
    internal ResourceCatalog Catalog => catalog;
    private readonly Dictionary<int,ILookup<int,ScheduleRow>> tables = [];
    private HashSet<int>? levels;
    private HashSet<int> Levels => levels ??= Table(33).Where(g => g.Count() == 1).Select(g => g.Key).ToHashSet();
    public RecoveryRules Recovery => new(Levels, Row);
    public PortalRules Portal => new(Levels, Row);

    public SceneRules(string root) : this(ResourceCatalog.Read(root)) { }
    internal SceneRules(ResourceCatalog catalog) => this.catalog = catalog;

    private ILookup<int,ScheduleRow> Table(int id)
    {
        if (!tables.TryGetValue(id, out var index))
        {
            int keyColumn = id == EquipmentAppearance.ModelTable ? 1 : 0;
            index = catalog.ReadScheduleRows(id,keyColumn,1).ToLookup(r => r.EventId);
            tables.Add(id,index);
        }
        return index;
    }

    internal (ushort Physical,ushort Spell) DamageFactors(int level)
    {
        var cells=Row(33,level);
        if(level<=0 || cells is not { Count: >=10 }) throw new InvalidDataException("missing combat level");
        ushort Factor(int column,ushort fallback)
        {
            int value=cells[column]=="" ? 0 : KeyIndex.Decimal(cells[column]) ?? throw new InvalidDataException("invalid level factor");
            return value>0 ? checked((ushort)value) : fallback;
        }
        return (Factor(8,11),Factor(9,3));
    }

    internal int StackLimit(ushort template)
    {
        string? raw = Row(EquipmentRuntime.ItemTable,template)?.ElementAtOrDefault(ItemColumns.StackLimit)?.Trim();
        if (raw == "") return 0;
        if (KeyIndex.Decimal(raw ?? "") is not int value || value > ushort.MaxValue)
            throw new InvalidDataException("invalid stack limit");
        return value;
    }

    internal IReadOnlyList<string>? Row(int table, int key) => Table(table)[key].SingleOrDefault()?.Cells;
}
