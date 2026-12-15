namespace Server;

static class MeshMarkerTests
{
    [Test] static void mesh_priority_and_strict_vertical_threshold()
    {
        const ulong root = (1UL<<63)|(1UL<<61)|(1UL<<54);
        var nav = new NpcFreeNavigation(new(root,0,0,4096,1,[]),12,(_,_)=>-5);
        var raw = DnmMeshTests.Mesh();
        var reverse = DnmMesh.Decode(raw);
        // Reverse the second triangle from (2,1,3) to (2,3,1) in the serialized fixture.
        int secondFace = 27 + 2*2 + 4*12 + 12;
        System.Buffers.Binary.BinaryPrimitives.WriteInt32LittleEndian(raw.AsSpan(secondFace+4),3);
        System.Buffers.Binary.BinaryPrimitives.WriteInt32LittleEndian(raw.AsSpan(secondFace+8),1);
        var mesh = DnmMesh.Decode(raw);
        var meshes = new Dictionary<string,DnmMesh>{{"00001",mesh}};
        var resolver = new MeshMarkerResolver(nav,meshes);
        var point = new RefreshMarker("a",.9,.49,.9,"90");
        var reversed = new MeshMarkerResolver(nav,new Dictionary<string,DnmMesh>{{"00001",reverse}});
        Check.Equal(root,reversed.Resolve(point,false)!.NavigationId);
        var hit = resolver.Resolve(point,false)!;
        Check.True(hit.Mesh);
        Check.Equal(0d,hit.MeshHeight);
        Check.Equal(270,hit.PortalYaw);
        Check.Equal(root,resolver.Resolve(point with { Y=.5 },false)!.NavigationId);
        meshes.Add("00002",mesh);
        var ambiguous = resolver.Resolve(point,false);
        var scene = new SceneRefreshObjects();
        var defs = new NpcDefinitions(ResourceCatalog.Read(Check.ResourceRoot));
        var result = FirstNpcDispatch.Run(scene,defs,nav,1,[new(1,1,false,[6110],[ambiguous])],[0],[]);
        Check.Equal("mesh_ambiguous",result.Single().State);
        Check.Equal(0,scene.Query(1).Length);
    }
}
