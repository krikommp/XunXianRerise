namespace Server;

static class GroundSegmentTests
{
    [Test] static void mesh_segment_requires_directed_adjacency_and_no_door()
    {
        var nav = new NpcFreeNavigation(new(1,0,0,4096,1,[]),12,(_,_)=>-5);
        MeshMarkerResolver Resolver(bool door=false,bool connected=true) => new(nav,
            new Dictionary<string,DnmMesh>{{"00001",DnmMesh.Decode(DnmMeshTests.Mesh(square:true,door:door,connected:connected))}});
        var start = new RefreshPlacement(new(.25,.25),0,0,"archive_mesh");
        var end = new NpcFreePosition(.75,.75);
        var path = Resolver();
        var hit = path.GroundSegment(start,end);
        Check.True(hit is { Height:0,Method:"archive_mesh" });
        Check.True(path.GroundSegment(hit!,start.Point)==null);
        Check.True(Resolver(door:true).GroundSegment(start,end)==null);
        Check.True(Resolver(connected:false).GroundSegment(start,end)==null);
        Check.True(path.GroundSegment(start,new(.5,.5))==null);
        Check.True(path.GroundSegment(start,new(2,2))==null);
    }
}
