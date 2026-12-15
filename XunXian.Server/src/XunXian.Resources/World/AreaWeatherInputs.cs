using XunXian.Resources.Tables;

namespace XunXian.Resources.World;

public sealed record WeatherCellLocation(int TableId, string Path, int Line, int Column);

public sealed record WeatherArrayInfo(
    WeatherCellLocation Source,
    int DeclaredType,
    string? Raw,
    string Status);

public sealed record AdministrativeRegionInfo(
    int TableId,
    int? Key,
    string Status,
    string? Path,
    int? Line,
    string? Alias,
    WeatherArrayInfo? Weather);

public sealed record AreaWeatherEntry(
    int Ordinal,
    int AreaId,
    string? Alias,
    WeatherCellLocation? Source,
    bool DuplicateAreaKey,
    string TypeStatus,
    string? AdministrativeKeyRaw,
    int? AdministrativeKey,
    int? AdministrativeLookupKey,
    AdministrativeRegionInfo AdministrativeRegion,
    string WeatherInputGate);

public sealed record AreaWeatherQueryResult(
    int SceneId,
    string Status,
    WeatherCellLocation? SceneSource,
    string? SequenceSource,
    string? SceneFolder,
    string? SceneTypeRaw,
    int[]? OriginalIds,
    string? SceneAreaRaw,
    int[] EffectiveIds,
    AreaWeatherEntry[] Entries,
    int? DeclaredType,
    string[] MissingMembers);

public sealed class AreaWeatherInputs
{
    public const int AreaTable = 121;
    public const int AdminTable = 122;
    public const int SceneTable = 123;
    public const int AreaAdminKeyColumn = 11;
    public const int AdminWeatherColumn = 9;

    private readonly SceneAreaIndex? index;
    private readonly LoadedTable? areas;
    private readonly LoadedTable? scenes;
    private readonly LoadedTable? administrative;
    private readonly string[] missingMembers;

    public AreaWeatherInputs(
        SceneAreaIndex? index,
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, IReadOnlyList<string>>? missing = null)
    {
        this.index = index;
        areas = tables.GetValueOrDefault(AreaTable);
        scenes = tables.GetValueOrDefault(SceneTable);
        administrative = tables.GetValueOrDefault(AdminTable);
        var list = new List<string>();
        if (missing != null)
        {
            foreach (int t in new[] { SceneTable, AreaTable, AdminTable })
            {
                if (missing.TryGetValue(t, out var m))
                {
                    list.AddRange(m);
                }
            }
        }
        missingMembers = list.ToArray();
    }

    public AreaWeatherQueryResult Query(int sceneId)
    {
        int? typeCode = areas?.TypeCode(AreaAdminKeyColumn);
        if (index == null)
        {
            return Empty(sceneId, "tables_unavailable", typeCode);
        }
        if (!index.ValidSchema)
        {
            return Empty(sceneId, "incompatible_scene_area_schema", typeCode);
        }
        if (index.AmbiguousSceneIds.Contains(sceneId))
        {
            return Empty(sceneId, "ambiguous_scene", typeCode);
        }
        if (!index.Scenes.TryGetValue(sceneId, out var scene))
        {
            return Empty(sceneId, "scene_missing", typeCode);
        }

        var registered = scene.Registered.ToDictionary(p => p.AreaId, p => p.Row);
        var entries = new AreaWeatherEntry[scene.EffectiveIds.Length];
        for (int ordinal = 0; ordinal < scene.EffectiveIds.Length; ordinal++)
        {
            int areaId = scene.EffectiveIds[ordinal];
            registered.TryGetValue(areaId, out var row);
            entries[ordinal] = BuildEntry(ordinal, areaId, row, typeCode);
        }

        string status = scene.Derived || scene.OriginalIds != null ? "found" : "invalid_scene_area_sequence";
        return new AreaWeatherQueryResult(
            SceneId: sceneId,
            Status: status,
            SceneSource: new WeatherCellLocation(SceneTable, scene.SceneRow.Path, scene.SceneRow.Line, 2),
            SequenceSource: scene.Derived ? "area_table" : "scene_table",
            SceneFolder: Cell(scene.SceneRow, 0),
            SceneTypeRaw: Cell(scene.SceneRow, 3),
            OriginalIds: scene.OriginalIds,
            SceneAreaRaw: Cell(scene.SceneRow, 2),
            EffectiveIds: scene.EffectiveIds,
            Entries: entries,
            DeclaredType: typeCode,
            MissingMembers: missingMembers);
    }

    private AreaWeatherQueryResult Empty(int sceneId, string status, int? declaredType) =>
        new(sceneId, status, null, null, null, null, null, null, [], [], declaredType, missingMembers);

    private AreaWeatherEntry BuildEntry(int ordinal, int areaId, LoadedTableRow? row, int? typeCode)
    {
        string? raw = row != null ? Cell(row, AreaAdminKeyColumn) : null;
        var (typeStatus, key) = ClassifyAreaKey(row, typeCode, raw);
        int? lookupKey = typeStatus == "cell_blank" ? 0 : key;
        var region = LookupAdministrativeRow(lookupKey);

        string gate;
        if (row == null)
        {
            gate = "skip_missing_area_row";
        }
        else if (region.Status == "row_missing")
        {
            gate = "skip_missing_administrative_row";
        }
        else if (region.Status == "found" && region.Weather?.Status is "empty" or "nonempty")
        {
            gate = region.Weather.Status == "empty" ? "skip_empty_weather_array" : "weather_array_present";
        }
        else
        {
            gate = "input_unverified";
        }

        return new AreaWeatherEntry(
            Ordinal: ordinal,
            AreaId: areaId,
            Alias: row != null ? Cell(row, 2) : null,
            Source: row != null ? new WeatherCellLocation(AreaTable, row.Path, row.Line, AreaAdminKeyColumn) : null,
            DuplicateAreaKey: areas?.AmbiguousKeys.Contains(areaId) ?? false,
            TypeStatus: typeStatus,
            AdministrativeKeyRaw: raw,
            AdministrativeKey: key,
            AdministrativeLookupKey: lookupKey,
            AdministrativeRegion: region,
            WeatherInputGate: gate);
    }

    private AdministrativeRegionInfo LookupAdministrativeRow(int? key)
    {
        if (key == null)
        {
            return new AdministrativeRegionInfo(AdminTable, null, "not_queried", null, null, null, null);
        }
        if (administrative == null || administrative.Members.Count == 0)
        {
            return new AdministrativeRegionInfo(AdminTable, key, "table_unavailable", null, null, null, null);
        }
        if (administrative.AmbiguousKeys.Contains(key.Value))
        {
            return new AdministrativeRegionInfo(AdminTable, key, "ambiguous_row", null, null, null, null);
        }
        if (!administrative.ByKey.TryGetValue(key.Value, out var row))
        {
            return new AdministrativeRegionInfo(AdminTable, key, "row_missing", null, null, null, null);
        }

        return new AdministrativeRegionInfo(
            AdminTable,
            key,
            "found",
            row.Path,
            row.Line,
            Cell(row, 2),
            ParseWeatherArray(row, administrative.TypeCode(AdminWeatherColumn)));
    }

    private static (string Status, int? Key) ClassifyAreaKey(LoadedTableRow? row, int? typeCode, string? raw)
    {
        if (row == null) return ("row_missing", null);
        if (raw == null) return ("cell_missing", null);
        if (typeCode != 0) return ("incompatible_type", null);
        if (raw.Length == 0) return ("cell_blank", null);
        try
        {
            return ("integer", TableReader.ParseInt(raw));
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return ("invalid_integer", null);
        }
    }

    private static WeatherArrayInfo ParseWeatherArray(LoadedTableRow row, int typeCode)
    {
        string? raw = Cell(row, AdminWeatherColumn);
        var source = new WeatherCellLocation(AdminTable, row.Path, row.Line, AdminWeatherColumn);
        if (raw == null) return new WeatherArrayInfo(source, typeCode, null, "cell_missing");
        if (typeCode != 4) return new WeatherArrayInfo(source, typeCode, raw, "incompatible_type");
        if (raw.Length == 0) return new WeatherArrayInfo(source, typeCode, raw, "empty");

        try
        {
            var parts = raw.Split('*');
            foreach (var part in parts)
            {
                _ = TableReader.ParseInt(part);
            }
            return new WeatherArrayInfo(source, typeCode, raw, parts.Length % 2 != 0 ? "incomplete_pair" : "nonempty");
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new WeatherArrayInfo(source, typeCode, raw, "invalid_integer_array");
        }
    }

    private static string? Cell(LoadedTableRow row, int column) =>
        column < row.Cells.Length ? row.Cells[column] : null;
}
