using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Inventory;

public sealed record ItemCandidate(int? ItemId, LoadedTableRow Row);

public sealed class ItemCategoryIndex
{
    public const int ItemTable = 41;
    public const int CategoryColumn = 3;

    public IReadOnlyDictionary<int, ItemCandidate[]> Groups { get; }
    public int Rows { get; }
    public int SkippedEmpty { get; }
    public int SkippedInvalid { get; }
    public string[] MissingMembers { get; }
    public bool ValidSchema { get; }

    private ItemCategoryIndex(
        Dictionary<int, ItemCandidate[]> groups,
        int rows,
        int skippedEmpty,
        int skippedInvalid,
        string[] missingMembers,
        bool validSchema)
    {
        Groups = groups;
        Rows = rows;
        SkippedEmpty = skippedEmpty;
        SkippedInvalid = skippedInvalid;
        MissingMembers = missingMembers;
        ValidSchema = validSchema;
    }

    public static ItemCategoryIndex FromTable(LoadedTable table, IEnumerable<string>? missingMembers = null)
    {
        ArgumentNullException.ThrowIfNull(table);
        var groups = new Dictionary<int, List<ItemCandidate>>();
        int empty = 0;
        int invalid = 0;
        bool validSchema = table.Registration.KeyColumn == 0 && table.TypeCode(CategoryColumn) == 0;

        if (validSchema)
        {
            foreach (var row in table.Records)
            {
                string raw = CategoryColumn < row.Cells.Length ? row.Cells[CategoryColumn] : "";
                if (raw.Length == 0)
                {
                    empty++;
                    continue;
                }

                int category;
                try
                {
                    category = TableReader.ParseInt(raw);
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    invalid++;
                    continue;
                }

                int? itemId;
                try
                {
                    itemId = row.Cells.Length > 0 ? TableReader.ParseInt(row.Cells[0]) : null;
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    itemId = null;
                }

                if (!groups.TryGetValue(category, out var list))
                {
                    list = [];
                    groups[category] = list;
                }
                list.Add(new ItemCandidate(itemId, row));
            }
        }

        // Native inserts each same-key row before the current lower bound.
        var ordered = new Dictionary<int, ItemCandidate[]>(groups.Count);
        foreach (var category in groups.Keys.OrderBy(k => k))
        {
            var list = groups[category];
            list.Reverse();
            ordered[category] = list.ToArray();
        }

        return new ItemCategoryIndex(ordered, table.Records.Count, empty, invalid, missingMembers?.ToArray() ?? [], validSchema);
    }

    public ItemCandidate[] Candidates(int category) =>
        Groups.TryGetValue(category, out var list) ? list : [];

    public string Status =>
        !ValidSchema
            ? "incompatible_schema"
            : (MissingMembers.Length > 0 || SkippedInvalid > 0 ? "partial" : "loaded");
}
