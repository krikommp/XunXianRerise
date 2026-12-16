using Server;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.Text;

namespace XunXian.Resources.World;

public sealed record TableSetSummary(
    int Registered,
    int LoadedFromFiles,
    IReadOnlyDictionary<int, IReadOnlyList<string>> MissingMembers,
    IReadOnlyDictionary<int, int> SkippedBySide,
    IReadOnlyDictionary<string, string> Errors);

public sealed record TableInfoReport(
    int TableId,
    ResourceProvenance? Index,
    string Status,
    string? Detail = null,
    int? Side = null,
    int? IndexLine = null,
    int? KeyColumn = null,
    int? FirstRecord = null,
    string[]? RequestedMembers = null,
    IReadOnlyList<int>? ColumnTypes = null,
    IReadOnlyList<ResourceProvenance>? Members = null,
    IReadOnlyList<string>? MissingMembers = null,
    int? Records = null,
    int? IndexedKeys = null,
    int? AmbiguousKeys = null,
    int? InvalidKeys = null);

public sealed class TableSet
{
    public TableManager Manager { get; }
    public IReadOnlyDictionary<int, int> Skipped { get; }
    public IReadOnlyDictionary<string, string> Errors { get; }
    public IReadOnlyDictionary<int, IReadOnlyList<string>> MissingMembers { get; }

    public TableSet(
        TableManager manager,
        IReadOnlyDictionary<int, int> skipped,
        IReadOnlyDictionary<string, string> errors,
        IReadOnlyDictionary<int, IReadOnlyList<string>> missingMembers)
    {
        Manager = manager;
        Skipped = skipped;
        Errors = errors;
        MissingMembers = missingMembers;
    }

    public static TableSet Load(WorldResources resources, string ns, IEnumerable<int>? ids = null)
    {
        ArgumentNullException.ThrowIfNull(resources);
        return Load(path => ResourceCatalog.ReadMounted(resources, ns, path), ids);
    }

    internal static TableSet Load(Func<string, ResourceBlob> read, IEnumerable<int>? ids = null)
    {
        var cache = new Dictionary<string, ResourceBlob>(StringComparer.Ordinal);
        ResourceBlob Read(string path)
        {
            if (!cache.TryGetValue(path, out var blob))
            {
                cache[path] = blob = read(path);
            }
            return blob;
        }

        TableCatalog catalog;
        try
        {
            catalog = TableCatalog.Read(Read);
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or FormatException or TableLoadException)
        {
            var emptyManager = TableManager.Load(_ => new ResourceBlob(TableReader.IndexFile, "empty", "", "h\n"u8.ToArray()), []);
            return new TableSet(
                emptyManager,
                new Dictionary<int, int>(),
                new Dictionary<string, string> { [TableReader.IndexFile] = ex.Message },
                new Dictionary<int, IReadOnlyList<string>>());
        }

        return LoadFromCatalog(catalog, Read, ids);
    }

    public static TableSet LoadFromCatalog(
        TableCatalog catalog,
        Func<string, ResourceBlob> read,
        IEnumerable<int>? ids = null,
        IList<SourceTableRecord>? sourceRecords = null)
    {
        ArgumentNullException.ThrowIfNull(catalog);
        ArgumentNullException.ThrowIfNull(read);

        var selection = ids?.Distinct().ToArray() ?? catalog.Registrations.Keys.ToArray();
        var loaded = new Dictionary<int, LoadedTable>();
        var skipped = new Dictionary<int, int>();
        var errors = new Dictionary<string, string>();
        var missing = new Dictionary<int, IReadOnlyList<string>>();

        foreach (int tableId in selection)
        {
            if (!catalog.Registrations.TryGetValue(tableId, out var registration))
            {
                errors[tableId.ToString()] = "unregistered";
                continue;
            }

            try
            {
                if (registration.Side is not (0 or 1))
                {
                    skipped[tableId] = registration.Side;
                }
                else
                {
                    var absent = new List<string>();
                    loaded[tableId] = TableLoader.LoadTable(registration, read, absent, sourceRecords);
                    if (absent.Count > 0)
                    {
                        missing[tableId] = absent.ToArray();
                    }
                }
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or FormatException or TableLoadException)
            {
                errors[tableId.ToString()] = ex.Message;
            }
        }

        // Construct TableManager via Load wrapper using already-loaded tables by re-exposing LoadFromCatalog through a lightweight internal factory:
        var manager = CreateManager(catalog.Index, loaded);
        return new TableSet(manager, skipped, errors, missing);
    }

    public TableSetSummary Summary()
    {
        var skippedBySide = Skipped.Values
            .GroupBy(v => v)
            .ToDictionary(g => g.Key, g => g.Count());
        return new TableSetSummary(
            Manager.Tables.Count,
            Manager.Tables.Values.Count(t => t.Members.Count > 0),
            MissingMembers,
            skippedBySide,
            Errors);
    }

    public TableInfoReport TableInfo(int tableId)
    {
        if (Errors.TryGetValue(TableReader.IndexFile, out var indexErr))
        {
            return new TableInfoReport(tableId, Manager.Index, "index_error", Detail: indexErr);
        }
        if (Skipped.TryGetValue(tableId, out var side))
        {
            return new TableInfoReport(tableId, Manager.Index, "filtered_side", Side: side);
        }
        if (Errors.TryGetValue(tableId.ToString(), out var detail))
        {
            return new TableInfoReport(tableId, Manager.Index,
                detail == "unregistered" ? "unregistered" : "load_error", Detail: detail);
        }
        if (!Manager.Tables.TryGetValue(tableId, out var table))
        {
            return new TableInfoReport(tableId, Manager.Index, "not_selected");
        }

        var missing = MissingMembers.GetValueOrDefault(tableId) ?? [];
        string status = missing.Count > 0
            ? (table.Members.Count > 0 ? "partial" : "missing_members")
            : (table.Records.Count > 0 ? "loaded" : "empty");

        return new TableInfoReport(
            TableId: tableId,
            Index: Manager.Index,
            Status: status,
            Side: table.Registration.Side,
            IndexLine: table.Registration.Line,
            KeyColumn: table.Registration.KeyColumn,
            FirstRecord: table.Registration.FirstRecord,
            RequestedMembers: table.Registration.Paths,
            ColumnTypes: table.ColumnTypes,
            Members: table.Members,
            MissingMembers: missing,
            Records: table.Records.Count,
            IndexedKeys: table.ByKey.Count,
            AmbiguousKeys: table.AmbiguousKeys.Count,
            InvalidKeys: table.InvalidKeys);
    }

    private static TableManager CreateManager(ResourceProvenance index, Dictionary<int, LoadedTable> loaded)
    {
        // Reuse TableManager via internal constructor/factory? Since TableManager's constructor is private,
        // invoke TableCatalog + TableLoader cleanly: add a minimal internal helper in TableLoader.cs if needed,
        // or expose internal constructor on TableManager. Let's check TableManager in TableLoader.cs.
        return TableManager.FromTables(index, loaded);
    }
}

public sealed record UnresolvedInclude(string Source, int Line, string Operand);

public sealed class WorldResourceSnapshot
{
    public TableSet Main { get; }
    public TableSet Dynamic { get; }
    public IReadOnlyDictionary<string, RefreshTextTable> Refresh { get; }
    public IReadOnlyDictionary<string, TextTable> OtherNamed { get; }
    public IReadOnlyDictionary<string, ScriptSource> Scripts { get; }
    public IReadOnlyList<UnresolvedInclude> UnresolvedIncludes { get; }
    public IReadOnlyDictionary<string, string> Errors { get; }
    public IReadOnlyDictionary<string, ResourceProvenance> ScriptSources { get; }
    public IReadOnlyDictionary<string, ResourceProvenance> RefreshSources { get; }
    public SceneAreaIndex? SceneAreas { get; }
    public AreaWeatherInputs AreaWeather { get; }
    public MerchantStartupIndex Merchants { get; }

    private WorldResourceSnapshot(
        TableSet main,
        TableSet dynamic,
        Dictionary<string, RefreshTextTable> refresh,
        Dictionary<string, TextTable> otherNamed,
        Dictionary<string, ScriptSource> scripts,
        List<UnresolvedInclude> unresolvedIncludes,
        Dictionary<string, string> errors,
        Dictionary<string, ResourceProvenance> scriptSources,
        Dictionary<string, ResourceProvenance> refreshSources,
        SceneAreaIndex? sceneAreas)
    {
        Main = main;
        Dynamic = dynamic;
        Refresh = refresh;
        OtherNamed = otherNamed;
        Scripts = scripts;
        UnresolvedIncludes = unresolvedIncludes;
        Errors = errors;
        ScriptSources = scriptSources;
        RefreshSources = refreshSources;
        SceneAreas = sceneAreas;
        AreaWeather = new AreaWeatherInputs(sceneAreas, main.Manager.Tables, main.MissingMembers);
        Merchants = MerchantStartupIndex.FromTables(main.Manager.Tables, main.MissingMembers);
    }

    public static WorldResourceSnapshot Load(
        WorldResources resources,
        IEnumerable<int>? mainIds = null,
        IEnumerable<int>? dynamicIds = null,
        ResourceCatalog? mainCatalog = null)
    {
        ArgumentNullException.ThrowIfNull(resources);
        var main = mainCatalog == null ? TableSet.Load(resources, "mb", mainIds) : TableSet.Load(mainCatalog.ReadBlob, mainIds);
        var dynamic = TableSet.Load(resources, "dynamicmb", dynamicIds);

        SceneAreaIndex? sceneAreas = null;
        if (main.Manager.Tables.TryGetValue(SceneAreaIndex.SceneTable, out var scenes) &&
            main.Manager.Tables.TryGetValue(SceneAreaIndex.AreaTable, out var areas))
        {
            var missing = new List<string>();
            if (main.MissingMembers.TryGetValue(SceneAreaIndex.SceneTable, out var sm)) missing.AddRange(sm);
            if (main.MissingMembers.TryGetValue(SceneAreaIndex.AreaTable, out var am)) missing.AddRange(am);
            sceneAreas = SceneAreaIndex.FromTables(scenes, areas, missing);
        }

        var refresh = new Dictionary<string, RefreshTextTable>(StringComparer.Ordinal);
        var otherNamed = new Dictionary<string, TextTable>(StringComparer.Ordinal);
        var errors = new Dictionary<string, string>(StringComparer.Ordinal);
        var refreshSources = new Dictionary<string, ResourceProvenance>(StringComparer.Ordinal);

        foreach (var path in (mainCatalog?.Names() ?? resources.Names("mb"))
            .Where(p => p.StartsWith("server/area_refresh/", StringComparison.Ordinal) ||
                        p.StartsWith("server/still_refresh/", StringComparison.Ordinal)))
        {
            try
            {
                var member = mainCatalog?.ReadBlob(path) ?? ResourceCatalog.ReadMounted(resources, "mb", path);
                var table = TextResources.LoadTsv(member.Data);
                var named = TextResources.AsRefresh(path, table);
                refreshSources[path] = member.Provenance();
                if (named == null)
                {
                    otherNamed[path] = table;
                }
                else
                {
                    refresh[path] = named;
                }
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or System.Text.DecoderFallbackException)
            {
                errors["mb/" + path] = ex.Message;
            }
        }

        var scripts = new Dictionary<string, ScriptSource>(StringComparer.Ordinal);
        var scriptSources = new Dictionary<string, ResourceProvenance>(StringComparer.Ordinal);
        foreach (var path in resources.Names("script"))
        {
            if (!path.EndsWith(".c", StringComparison.OrdinalIgnoreCase) &&
                !path.EndsWith(".h", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }
            try
            {
                var member = resources.Read("script", path);
                scripts[path] = TextResources.LoadScript(path, member.Data);
                scriptSources[path] = member.Describe();
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or System.Text.DecoderFallbackException)
            {
                errors["script/" + path] = ex.Message;
            }
        }

        var unresolved = new List<UnresolvedInclude>();
        foreach (var (path, script) in scripts)
        {
            foreach (var include in script.Includes)
            {
                if (include.Candidate == null || !scripts.ContainsKey(include.Candidate))
                {
                    unresolved.Add(new UnresolvedInclude(path, include.Line, include.Operand));
                }
            }
        }

        return new WorldResourceSnapshot(
            main, dynamic, refresh, otherNamed, scripts, unresolved, errors, scriptSources, refreshSources, sceneAreas);
    }
}
