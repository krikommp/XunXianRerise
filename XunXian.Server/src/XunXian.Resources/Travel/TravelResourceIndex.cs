using XunXian.Resources.Tables;
using XunXian.Resources.World;

namespace XunXian.Resources.Travel;

public sealed record TravelRowReference(int? Id, string State, string? Path = null, int? Line = null);

public sealed record TravelPathEntry(
    int? PathId,
    string Source,
    int Line,
    string? Alias,
    TravelRowReference FromArea,
    TravelRowReference ToArea);

public sealed record TravelLinkEntry(
    int? LinkId,
    string Source,
    int Line,
    TravelRowReference FromArea,
    TravelRowReference ToArea,
    int[]? PathIds,
    int[]? AreaIds,
    int? Price,
    bool SequenceEndpointsMatch,
    bool SequenceLengthMatches,
    TravelRowReference[] Legs,
    TravelRowReference[] Areas);

public sealed record TravelAreaEntry(
    int AreaId,
    string? Name,
    string? Alias,
    string? SceneIdsRaw,
    TravelRowReference[] Scenes);

public sealed record TravelIndexResult(
    string Status,
    TravelPathEntry[] Paths,
    TravelLinkEntry[] Links,
    IReadOnlyDictionary<int, TravelAreaEntry> Areas,
    int InvalidSequences,
    int LinkEndpointDisagreements,
    int LinkLengthDisagreements);

public static class TravelResourceIndex
{
    public const int AreaTable = 121;
    public const int SceneTable = 123;
    public const int PathTable = 125;
    public const int LinkTable = 130;

    public static readonly int[] TravelTables = [AreaTable, SceneTable, PathTable, LinkTable];

    public static TravelIndexResult Build(TableSet main)
    {
        ArgumentNullException.ThrowIfNull(main);

        foreach (int tableId in TravelTables)
        {
            var info = main.TableInfo(tableId);
            if (info.Status is not ("loaded" or "empty"))
            {
                return new TravelIndexResult("table_unavailable", [], [], new Dictionary<int, TravelAreaEntry>(), 0, 0, 0);
            }
        }

        var areas = main.Manager.Table(AreaTable);
        var scenes = main.Manager.Table(SceneTable);
        var paths = main.Manager.Table(PathTable);
        var links = main.Manager.Table(LinkTable);

        if (areas.Registration.KeyColumn != 1 ||
            scenes.Registration.KeyColumn != 1 ||
            paths.Registration.KeyColumn != 1 ||
            links.Registration.KeyColumn != 0 ||
            links.TypeCode(3) != 4 ||
            links.TypeCode(5) != 4 ||
            areas.TypeCode(16) != 4)
        {
            return new TravelIndexResult("unexpected_table_schema", [], [], new Dictionary<int, TravelAreaEntry>(), 0, 0, 0);
        }

        var areaDetails = new Dictionary<int, TravelAreaEntry>();

        TravelRowReference ResolveArea(int? key)
        {
            var reference = ResolveRow(areas, key);
            if (reference.State == "resolved" && key.HasValue && !areaDetails.ContainsKey(key.Value))
            {
                var row = areas.Row(key.Value);
                var sceneIds = ParseIntArray(Cell(row, 16)) ?? [];
                var sceneRefs = sceneIds.Select(id => ResolveRow(scenes, id)).ToArray();
                areaDetails[key.Value] = new TravelAreaEntry(
                    key.Value,
                    Cell(row, 0),
                    Cell(row, 2),
                    Cell(row, 16),
                    sceneRefs);
            }
            return reference;
        }

        var pathEntries = new List<TravelPathEntry>(paths.Records.Count);
        foreach (var row in paths.Records)
        {
            int? start = ParseId(Cell(row, 8));
            int? end = ParseId(Cell(row, 9));
            pathEntries.Add(new TravelPathEntry(
                TableLoader.TryExtractRowKey(row, 1),
                row.Path,
                row.Line,
                Cell(row, 0),
                ResolveArea(start),
                ResolveArea(end)));
        }

        var linkEntries = new List<TravelLinkEntry>(links.Records.Count);
        int invalidSequences = 0;
        int endpointDisagreements = 0;
        int lengthDisagreements = 0;

        foreach (var row in links.Records)
        {
            int? fromArea = ParseId(Cell(row, 1));
            int? toArea = ParseId(Cell(row, 2));
            int[]? pathIds = ParseIntArray(Cell(row, 3));
            int[]? areaIds = ParseIntArray(Cell(row, 5));
            int? price = ParseId(Cell(row, 4));

            bool endpointsMatch = false;
            bool lengthMatches = false;
            var legs = Array.Empty<TravelRowReference>();
            var areaRefs = Array.Empty<TravelRowReference>();

            if (pathIds == null || areaIds == null)
            {
                invalidSequences++;
            }
            else
            {
                endpointsMatch = areaIds.Length > 0 && fromArea == areaIds[0] && toArea == areaIds[^1];
                lengthMatches = pathIds.Length + 1 == areaIds.Length;
                if (!endpointsMatch) endpointDisagreements++;
                if (!lengthMatches) lengthDisagreements++;

                areaRefs = areaIds.Select(id => ResolveArea(id)).ToArray();
                legs = pathIds.Select(id => ResolveRow(paths, id)).ToArray();
            }

            linkEntries.Add(new TravelLinkEntry(
                TableLoader.TryExtractRowKey(row, 0),
                row.Path,
                row.Line,
                ResolveArea(fromArea),
                ResolveArea(toArea),
                pathIds,
                areaIds,
                price,
                endpointsMatch,
                lengthMatches,
                legs,
                areaRefs));
        }

        return new TravelIndexResult(
            "ok",
            pathEntries.ToArray(),
            linkEntries.ToArray(),
            areaDetails,
            invalidSequences,
            endpointDisagreements,
            lengthDisagreements);
    }

    private static TravelRowReference ResolveRow(LoadedTable table, int? key)
    {
        if (!key.HasValue) return new TravelRowReference(null, "invalid_key");
        try
        {
            var row = table.Row(key.Value);
            return new TravelRowReference(key.Value, "resolved", row.Path, row.Line);
        }
        catch (AmbiguousRowException)
        {
            return new TravelRowReference(key.Value, "ambiguous");
        }
        catch (MissingRowException)
        {
            return new TravelRowReference(key.Value, "missing");
        }
    }

    private static string? Cell(LoadedTableRow row, int column) =>
        column < row.Cells.Length ? row.Cells[column] : null;

    private static int? ParseId(string? raw)
    {
        if (string.IsNullOrEmpty(raw)) return null;
        try { return TableReader.ParseInt(raw); }
        catch (Exception ex) when (ex is FormatException or OverflowException) { return null; }
    }

    private static int[]? ParseIntArray(string? raw)
    {
        if (raw == null) return null;
        if (raw.Length == 0) return [];
        try
        {
            return raw.Split('*').Select(TableReader.ParseInt).ToArray();
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return null;
        }
    }
}
