using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Social;

public sealed record WorkshopRow(LoadedTableRow Row, int ActorCount, bool ValidCount);

public sealed record WorkshopQueryResult(
    int WorkshopId,
    string Status,
    string? Path = null,
    int? Line = null,
    string? ActorCountRaw = null,
    bool ActorCountValid = false,
    int ActorCount = 0);

public sealed class PetWorkshopIndex
{
    public const int PetWorkshopTable = 308;
    public const int ActorCountColumn = 18;

    public IReadOnlyDictionary<int, WorkshopRow> Rows { get; }
    public int RowCount { get; }
    public int UpperBound { get; }
    public int[] AmbiguousIds { get; }
    public string[] MissingMembers { get; }
    public IReadOnlyList<ResourceProvenance> Sources { get; }
    public bool ValidSchema { get; }

    private PetWorkshopIndex(
        Dictionary<int, WorkshopRow> rows,
        int rowCount,
        int upperBound,
        int[] ambiguousIds,
        string[] missingMembers,
        IReadOnlyList<ResourceProvenance> sources,
        bool validSchema)
    {
        Rows = rows;
        RowCount = rowCount;
        UpperBound = upperBound;
        AmbiguousIds = ambiguousIds;
        MissingMembers = missingMembers;
        Sources = sources;
        ValidSchema = validSchema;
    }

    public static PetWorkshopIndex FromTable(LoadedTable table, IEnumerable<string>? missingMembers = null)
    {
        ArgumentNullException.ThrowIfNull(table);
        int upperBound = table.Registration.KeyColumn == 1 && table.ByKey.Count > 0
            ? table.ByKey.Keys.Max()
            : 0;
        var ambiguous = upperBound > 65529 ? table.AmbiguousKeys : (IReadOnlySet<int>)new HashSet<int>();
        var rows = new Dictionary<int, WorkshopRow>();

        if (table.Registration.KeyColumn == 1)
        {
            foreach (var key in table.ByKey.Keys.OrderBy(k => k))
            {
                if (ambiguous.Contains(key))
                {
                    continue;
                }
                var row = table.ByKey[key];
                string raw = ActorCountColumn < row.Cells.Length ? row.Cells[ActorCountColumn] : "";
                try
                {
                    if (table.TypeCode(ActorCountColumn) != 0)
                    {
                        throw new FormatException("actor count requires an integer column");
                    }
                    int value = TableReader.ParseInt(raw.Length > 0 ? raw : "0");
                    int count = value > 0 && value < int.MaxValue ? value : 0;
                    rows[key] = new WorkshopRow(row, count, true);
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    rows[key] = new WorkshopRow(row, 0, false);
                }
            }
        }

        bool validSchema = table.Registration.KeyColumn == 1 && table.TypeCode(ActorCountColumn) == 0;
        return new PetWorkshopIndex(
            rows,
            table.Records.Count,
            Math.Max(upperBound, 0),
            ambiguous.OrderBy(k => k).ToArray(),
            missingMembers?.ToArray() ?? [],
            table.Members,
            validSchema);
    }

    public int[] ActorOrdinals(int workshopId)
    {
        if (!Rows.TryGetValue(workshopId, out var entry) || workshopId < 0 || workshopId >= UpperBound)
        {
            return [];
        }
        var ordinals = new int[entry.ActorCount];
        for (int i = 0; i < entry.ActorCount; i++)
        {
            ordinals[i] = i + 1;
        }
        return ordinals;
    }

    public WorkshopQueryResult Query(int workshopId)
    {
        if (!Rows.TryGetValue(workshopId, out var entry))
        {
            string missingStatus = AmbiguousIds.Contains(workshopId) ? "ambiguous_row" : "missing_row";
            return new WorkshopQueryResult(workshopId, missingStatus);
        }

        bool scanned = workshopId >= 0 && workshopId < UpperBound;
        string? raw = ActorCountColumn < entry.Row.Cells.Length ? entry.Row.Cells[ActorCountColumn] : null;
        return new WorkshopQueryResult(
            workshopId,
            scanned ? "scanned" : "outside_scan",
            entry.Row.Path,
            entry.Row.Line,
            raw,
            entry.ValidCount,
            ActorOrdinals(workshopId).Length);
    }
}
