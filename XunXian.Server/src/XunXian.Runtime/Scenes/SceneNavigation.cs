namespace Server;

// Static navigation data may be shared. Each scene instance gets its own writable door state.
public sealed class SceneNavigation
{
    private readonly DoorMesh[] doors;
    public NpcFreeNavigation Navigation { get; }
    public MeshMarkerResolver Resolver { get; }
    public int MeshCount => doors.Length;
    public SceneDoorState CreateDoors() => new(doors);

    public SceneNavigation(Func<string,byte[]> read)
    {
        var bytes = read("sitelist.txt");
        var sites = SiteList.Decode(bytes);
        Navigation = RectangleNavigation.Decode(read("recttree.drt"),bytes,read("height.float"));
        var meshes = sites.Sites.Select(s=>s.Id).Distinct(StringComparer.Ordinal)
            .ToDictionary(id=>id,id=>DnmMesh.Decode(read(id+".dnm")));
        Resolver = new(Navigation,meshes);
        doors = meshes.Select(pair=>DnmDoors.Bind(pair.Key,pair.Value,sites)).ToArray();
    }

    public RefreshPlacement? ResolveEntry(RefreshMarker marker)
    {
        var resolved = Resolver.Resolve(marker, literal: false);
        if (resolved is not { Failure: null, NavigationId: > 0 }) return null;

        var point = resolved.Portal;
        if (!resolved.Mesh && NpcFreePoint.FindRectangle(Navigation.Root, resolved.NavigationId) is not { State: 1 })
            return null;

        var height = resolved.MeshHeight ?? Navigation.Height(point.X, point.Z);
        return height is double ground && double.IsFinite(ground)
            ? new(point, resolved.NavigationId, ground, resolved.Mesh ? "archive_mesh" : "archive_rectangle")
            : null;
    }

    public static SceneNavigation Load(string areaDirectory)
    {
        string root=Path.GetFullPath(areaDirectory);
        return new(name=>File.ReadAllBytes(ResourceCatalog.MemberPath(root,name)));
    }
}
