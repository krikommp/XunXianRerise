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

    public static SceneNavigation Load(string areaDirectory)
    {
        string root=Path.GetFullPath(areaDirectory);
        return new(name=>File.ReadAllBytes(ResourceCatalog.MemberPath(root,name)));
    }
}
