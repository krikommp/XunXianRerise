namespace Server;

public sealed record SceneStill(int Id,NpcSource Source,int Template,int Appearance,NpcMarker Marker,StillDoorResult? Door);
public sealed record StillSpawn(string State,SceneStill? Object=null,int? RejectedId=null);

public sealed partial class SceneRefreshObjects
{
    private readonly Dictionary<NpcSource,SceneStill> stills=[];
    public SceneStill[] QueryStills(int area)=>stills.Values.Where(s=>s.Source.Area==area).ToArray();

    public StillSpawn InitializeStill(NpcSelection selection,ResourceCatalog catalog,SceneDoorState? doors=null,bool rejectSpace=false)
    {
        var source=selection.Source;
        if(stills.TryGetValue(source,out var previous)) return new("already_initialized",previous);
        if(selection.Marker is not {Failure:null} marker) return new("navigation_unresolved");
        var template=catalog.Lookup(87,selection.Template,3);
        if(template.Status!="ok" || template.Integer is not int appearance ||
            catalog.Lookup(83,appearance,1).Status!="ok") return new("object_definition_unavailable");
        var type=catalog.Lookup(87,selection.Template,4);
        bool door=type.Status=="ok" && type.Integer==7;
        int id=next++;
        if(rejectSpace) return new("space_rejected",RejectedId:id);
        var state=door?StillDoor.Apply(catalog,selection.Template,doors):null;
        var item=new SceneStill(id,source,selection.Template,appearance,marker,state);
        stills.Add(source,item);
        var cell=marker.Portal.Cell;
        counts[cell]=counts.GetValueOrDefault(cell)+1;
        return new("initialized",item);
    }
}
