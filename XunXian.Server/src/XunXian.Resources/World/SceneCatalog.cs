using System.Xml.Linq;
using Server;
using XunXian.Resources.Mount;
using XunXian.Resources.Navigation;
using XunXian.Resources.Tables;
using XunXian.Resources.Text;

namespace XunXian.Resources.World;

public sealed class MissingSceneComponentException(string sceneLabel, string directory, string path, string reason)
    : FileNotFoundException($"scene {sceneLabel}: resource/scn/{directory}/{path} ({reason})")
{
    public string DirectoryName { get; } = directory;
    public string ComponentPath { get; } = path;
    public string Reason { get; } = reason;
}

public sealed class InvalidSceneComponentException(string sceneLabel, string directory, string path, string detail)
    : Exception($"scene {sceneLabel}: resource/scn/{directory}/{path}: {detail}")
{
    public string ComponentPath { get; } = path;
}

public sealed record SceneEntry(int SceneId, string Directory, int SceneType);

public sealed record LoadedSceneResources(SceneEntry Entry, XElement Mark, TerrainHeight Terrain);

public sealed record LoadedNavigationResources(
    SceneEntry Entry,
    string[] Requests,
    TerrainHeight Height,
    NpcFreeRectangle RectTree,
    SiteList SiteList,
    AreaRelations Relations,
    string[] UnreferencedMeshes,
    IReadOnlyDictionary<string, ResourceProvenance> Sources);

public sealed class SceneCatalog
{
    public static readonly IReadOnlyDictionary<string, string> ComponentPaths =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["mark"] = "mark.xml",
            ["height"] = "area/height.float",
            ["drt"] = "area/recttree.drt",
            ["dar"] = "area/relation.dar",
            ["sitelist"] = "area/sitelist.txt",
        };

    public static readonly string[] NavigationPaths =
    [
        ComponentPaths["height"],
        ComponentPaths["drt"],
        ComponentPaths["sitelist"],
        ComponentPaths["dar"],
    ];

    private readonly WorldResources resources;
    private IReadOnlyList<string>? allNames;
    private readonly Dictionary<string, string[]> membersByDirectory = new(StringComparer.Ordinal);
    private readonly Dictionary<string, object> decodedComponents = new(StringComparer.Ordinal);
    private readonly Dictionary<int, LoadedSceneResources> loadedScenes = [];
    private readonly Dictionary<string, ResourceProvenance> sources = new(StringComparer.Ordinal);

    public IReadOnlyDictionary<int, SceneEntry> Entries { get; }
    public IReadOnlyDictionary<string, ResourceProvenance> Sources => sources;

    public SceneCatalog(WorldResources resources, TableManager? manager = null)
    {
        ArgumentNullException.ThrowIfNull(resources);
        this.resources = resources;

        manager ??= TableManager.Load(path =>
        {
            var m = resources.Read("mb", path);
            return new ResourceBlob(path, m.Source, m.Origin, m.Data, m.RootBlock);
        }, [123]);

        var table = manager.Table(123);
        if (table.Registration.KeyColumn != 1 || table.InvalidKeys > 0 || table.AmbiguousKeys.Count > 0)
        {
            throw new InvalidDataException(
                $"table 123 requires unique integer IDs in column 1 (key column {table.Registration.KeyColumn})");
        }

        var entries = new Dictionary<int, SceneEntry>();
        foreach (var (sceneId, row) in table.ByKey)
        {
            if (row.Cells.Length < 4)
            {
                throw new InvalidDataException($"invalid scene {sceneId} in {row.Path} line {row.Line}");
            }
            string directory = TableReader.ResourcePath(row.Cells[0]);
            int sceneType = TableReader.ParseInt(row.Cells[3]);
            entries[sceneId] = new SceneEntry(sceneId, directory, sceneType);
        }
        Entries = entries;
    }

    public SceneEntry Lookup(int sceneId) =>
        Entries.TryGetValue(sceneId, out var entry)
            ? entry
            : throw new KeyNotFoundException($"unknown scene ID {sceneId} in table 123");

    public SceneEntry[] PreloadCandidates() =>
        Entries.Values.Where(e => e.SceneType is 1 or 33).ToArray();

    public string[] Members(int sceneId) => MembersForDirectory(Lookup(sceneId).Directory);

    public string[] MembersForDirectory(string directory)
    {
        var dir = TableReader.ResourcePath(directory);
        if (membersByDirectory.TryGetValue(dir, out var cached))
        {
            return cached;
        }

        allNames ??= resources.Names("scn");
        string prefix = dir + "/";
        var paths = new List<string>();
        foreach (var name in allNames)
        {
            if (name.StartsWith(prefix, StringComparison.Ordinal))
            {
                paths.Add(name[prefix.Length..]);
            }
        }

        cached = paths.ToArray();
        membersByDirectory[dir] = cached;
        return cached;
    }

    public string ComponentStatus(int sceneId, string nameOrPath) =>
        ComponentStatusForDirectory(Lookup(sceneId).Directory, nameOrPath);

    public string ComponentStatusForDirectory(string directory, string nameOrPath)
    {
        var suffix = TableReader.ResourcePath(ComponentPaths.GetValueOrDefault(nameOrPath, nameOrPath));
        var members = MembersForDirectory(directory);
        if (members.Length == 0) return "missing_directory";
        return members.Contains(suffix, StringComparer.Ordinal) ? "available" : "missing_component";
    }

    public object LoadComponent(int sceneId, string nameOrPath) =>
        LoadComponentByDirectory(sceneId.ToString(), Lookup(sceneId).Directory, nameOrPath);

    public object LoadComponentByDirectory(string sceneLabel, string directory, string nameOrPath)
    {
        var dir = TableReader.ResourcePath(directory);
        var suffix = TableReader.ResourcePath(ComponentPaths.GetValueOrDefault(nameOrPath, nameOrPath));
        var path = $"{dir}/{suffix}";
        if (decodedComponents.TryGetValue(path, out var existing))
        {
            return existing;
        }

        var members = MembersForDirectory(dir);
        MountedResource member;
        try
        {
            member = resources.Read("scn", path);
        }
        catch (FileNotFoundException)
        {
            string reason = members.Length > 0 ? "missing_component" : "missing_directory";
            throw new MissingSceneComponentException(sceneLabel, dir, suffix, reason);
        }

        object decoded;
        try
        {
            decoded = DecodeSceneResource(suffix, member.Data);
        }
        catch (Exception ex) when (ex is InvalidDataException or FormatException or OverflowException or System.Xml.XmlException or System.Text.DecoderFallbackException)
        {
            throw new InvalidSceneComponentException(sceneLabel, dir, suffix, ex.Message);
        }

        sources[path] = member.Describe();
        decodedComponents[path] = decoded;
        if (!members.Contains(suffix, StringComparer.Ordinal))
        {
            membersByDirectory[dir] = members.Append(suffix).OrderBy(s => s, StringComparer.Ordinal).ToArray();
        }
        return decoded;
    }

    public LoadedSceneResources Load(int sceneId)
    {
        var entry = Lookup(sceneId);
        if (!loadedScenes.TryGetValue(sceneId, out var loaded))
        {
            var mark = (XElement)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "mark");
            var terrain = (TerrainHeight)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "height");
            loaded = new LoadedSceneResources(entry, mark, terrain);
            loadedScenes[sceneId] = loaded;
        }
        return loaded;
    }

    public LoadedNavigationResources LoadNavigation(int sceneId)
    {
        var entry = Lookup(sceneId);
        var height = (TerrainHeight)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "height");
        var rectTree = (NpcFreeRectangle)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "drt");
        var siteList = (SiteList)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "sitelist");
        var relations = (AreaRelations)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, "dar");

        var requests = new List<string>(NavigationPaths);
        var referencedMeshes = new HashSet<string>(StringComparer.Ordinal);
        foreach (var site in siteList.Sites)
        {
            string meshSuffix = $"area/{site.Id}.dnm";
            requests.Add(meshSuffix);
            referencedMeshes.Add(meshSuffix);
            _ = (DnmMesh)LoadComponentByDirectory(sceneId.ToString(), entry.Directory, meshSuffix);
        }

        string[] unreferenced = MembersForDirectory(entry.Directory)
            .Where(m => m.StartsWith("area/", StringComparison.Ordinal) &&
                        m.EndsWith(".dnm", StringComparison.Ordinal) &&
                        !referencedMeshes.Contains(m))
            .ToArray();

        return new LoadedNavigationResources(
            entry,
            requests.ToArray(),
            height,
            rectTree,
            siteList,
            relations,
            unreferenced,
            sources);
    }

    private static object DecodeSceneResource(string suffix, byte[] data)
    {
        if (suffix.Equals("mark.xml", StringComparison.Ordinal))
        {
            var text = TextResources.DecodeText(data).Text;
            var doc = XDocument.Parse(text, LoadOptions.None);
            return doc.Root ?? throw new InvalidDataException("mark.xml has no root element");
        }
        if (suffix.Equals("area/height.float", StringComparison.Ordinal))
        {
            return TerrainHeight.Decode(data);
        }
        if (suffix.Equals("area/recttree.drt", StringComparison.Ordinal))
        {
            return RectangleTree.Decode(data);
        }
        if (suffix.Equals("area/sitelist.txt", StringComparison.Ordinal))
        {
            return SiteList.Decode(data);
        }
        if (suffix.Equals("area/relation.dar", StringComparison.Ordinal))
        {
            return AreaRelations.Decode(data);
        }
        if (suffix.StartsWith("area/", StringComparison.Ordinal) && suffix.EndsWith(".dnm", StringComparison.Ordinal))
        {
            return DnmMesh.Decode(data);
        }
        throw new InvalidDataException($"unsupported scene resource '{suffix}'");
    }
}
