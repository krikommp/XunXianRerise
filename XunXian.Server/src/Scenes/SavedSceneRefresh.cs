namespace Server;

public sealed partial class SavedScene
{
    private SceneNavigation? navigation;
    private SceneDoorState? doors;

    public void AttachNavigation(SceneNavigation source)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        ArgumentNullException.ThrowIfNull(source);
        if (navigation != null) throw new InvalidOperationException("navigation already attached");
        doors = source.CreateDoors();
        navigation = source;
    }

    public DoorSnapshot Door(string name,bool? closed=null)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        return (doors ?? throw new InvalidOperationException("navigation not attached")).DoorByName(name,closed);
    }

    private string? AreaError(ResourceCatalog catalog,int area)
    {
        var scene=catalog.Lookup(123,Template.SceneId,0);
        if (scene.Status!="ok") return "scene_"+scene.Status;
        var owners=catalog.Lookup(121,area,16);
        if (owners.Status!="ok") return "area_"+owners.Status;
        var type=catalog.SingleRegistration(121).TypeDeclaration.Split('*').ElementAtOrDefault(16);
        if (type!="4") return "invalid_area_scenes";
        if (owners.IntegerList is not {} ids) return "invalid_area_scenes";
        return ids.Contains((int)Template.SceneId) ? null : "area_scene_mismatch";
    }

    public (AreaRefreshBatch Batch, SpawnResult[] Results) RefreshNpcs(ResourceCatalog catalog,
        RefreshMarkers markers, int area, int[] candidates, int[] markerDraws, int[]? directions=null)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        var nav=navigation ?? throw new InvalidOperationException("navigation not attached");
        if (AreaError(catalog,area) is string error) return (new(error,[]),[]);
        var batch=AreaRefreshTable.ReadAll(catalog,area,markers,nav.Resolver.Resolve,directions!=null);
        var rows=batch.Entries.Select(e=>e.Result.Row).OfType<NpcRefreshRow>();
        return (batch,FirstNpcDispatch.Run(Refresh,new NpcDefinitions(catalog),nav.Navigation,
            area,rows,candidates,markerDraws,directions));
    }

    public StillSpawn RefreshStill(ResourceCatalog catalog,RefreshMarkers markers,int area,int key)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        var nav=navigation ?? throw new InvalidOperationException("navigation not attached");
        if (AreaError(catalog,area) is string error) return new(error);
        var result=AreaRefreshTable.Resolve(catalog,area,key,markers,nav.Resolver.Resolve,still:true);
        if (result.Row is not { } row) return new(result.Status);
        if (row is not { Count:1, Candidates.Length:1, RandomMarkers:false }) return new("explicit_draws_required");
        var selection=FirstNpcDispatch.Plan(area,[row],[0],[]).Single();
        return Refresh.InitializeStill(selection,catalog,doors);
    }
}
