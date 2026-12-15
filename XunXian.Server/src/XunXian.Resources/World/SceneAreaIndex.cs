using XunXian.Resources.Tables;

namespace XunXian.Resources.World;

public sealed record SceneAreas(
    int SceneId,
    LoadedTableRow SceneRow,
    int[]? OriginalIds,
    int[] EffectiveIds,
    bool Derived,
    (int AreaId, LoadedTableRow Row)[] Registered,
    int[] Missing)
{
    public bool? Changed => OriginalIds != null ? !EffectiveIds.SequenceEqual(OriginalIds) : null;
    public string Source => Derived ? "area_table" : "scene_table";
}

public sealed class SceneAreaIndex
{
    public const int SceneTable = 123;
    public const int AreaTable = 121;

    public IReadOnlyDictionary<int, SceneAreas> Scenes { get; }
    public int InvalidOwners { get; }
    public int InvalidOriginal { get; }
    public int[] AmbiguousSceneIds { get; }
    public ResourceProvenance[] Sources { get; }
    public bool ValidSchema { get; }
    public string[] MissingMembers { get; }

    private SceneAreaIndex(
        Dictionary<int, SceneAreas> scenes,
        int invalidOwners,
        int invalidOriginal,
        int[] ambiguousSceneIds,
        ResourceProvenance[] sources,
        bool validSchema,
        string[] missingMembers)
    {
        Scenes = scenes;
        InvalidOwners = invalidOwners;
        InvalidOriginal = invalidOriginal;
        AmbiguousSceneIds = ambiguousSceneIds;
        Sources = sources;
        ValidSchema = validSchema;
        MissingMembers = missingMembers;
    }

    public static SceneAreaIndex FromTables(LoadedTable scenes, LoadedTable areas, IEnumerable<string>? missingMembers = null)
    {
        ArgumentNullException.ThrowIfNull(scenes);
        ArgumentNullException.ThrowIfNull(areas);

        bool validSchema = scenes.Registration.KeyColumn == 1 &&
                           areas.Registration.KeyColumn == 1 &&
                           scenes.TypeCode(2) == 4 &&
                           areas.TypeCode(16) == 4;

        var owners = new Dictionary<int, List<int>>();
        var result = new Dictionary<int, SceneAreas>();
        int invalidOwners = 0;
        int invalidOriginal = 0;

        if (validSchema)
        {
            foreach (var row in areas.Records)
            {
                int areaId;
                int[] sceneIds;
                try
                {
                    if (row.Cells.Length <= 1) throw new IndexOutOfRangeException();
                    areaId = TableReader.ParseInt(row.Cells[1]);
                    sceneIds = ParseIds(row, 16);
                }
                catch (Exception ex) when (ex is IndexOutOfRangeException or FormatException or OverflowException)
                {
                    invalidOwners++;
                    continue;
                }

                foreach (int sceneId in sceneIds.Distinct())
                {
                    if (!owners.TryGetValue(sceneId, out var list))
                    {
                        list = [];
                        owners[sceneId] = list;
                    }
                    list.Add(areaId);
                }
            }

            foreach (var (sceneId, sceneRow) in scenes.ByKey)
            {
                if (scenes.AmbiguousKeys.Contains(sceneId))
                {
                    continue;
                }

                int[]? original;
                try
                {
                    original = ParseIds(sceneRow, 2);
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    original = null;
                    invalidOriginal++;
                }

                bool hasDerived = owners.TryGetValue(sceneId, out var derived) && derived.Count > 0;
                int[] effective = hasDerived ? derived!.ToArray() : (original ?? []);

                var registered = new List<(int AreaId, LoadedTableRow Row)>();
                var missing = new List<int>();
                foreach (int areaId in effective)
                {
                    if (areas.ByKey.TryGetValue(areaId, out var areaRow))
                    {
                        registered.Add((areaId, areaRow));
                    }
                    else
                    {
                        missing.Add(areaId);
                    }
                }

                result[sceneId] = new SceneAreas(
                    sceneId,
                    sceneRow,
                    original,
                    effective,
                    hasDerived,
                    registered.ToArray(),
                    missing.ToArray());
            }
        }

        return new SceneAreaIndex(
            result,
            invalidOwners,
            invalidOriginal,
            scenes.AmbiguousKeys.OrderBy(k => k).ToArray(),
            [.. scenes.Members, .. areas.Members],
            validSchema,
            missingMembers?.ToArray() ?? []);
    }

    public string Status =>
        !ValidSchema
            ? "incompatible_schema"
            : (InvalidOwners > 0 || InvalidOriginal > 0 || AmbiguousSceneIds.Length > 0 || MissingMembers.Length > 0
                ? "partial"
                : "loaded");

    private static int[] ParseIds(LoadedTableRow row, int column)
    {
        string raw = column < row.Cells.Length ? row.Cells[column] : "";
        return raw.Length == 0 ? [] : raw.Split('*').Select(TableReader.ParseInt).ToArray();
    }
}
