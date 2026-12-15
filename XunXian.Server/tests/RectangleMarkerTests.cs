namespace Server;

static class RectangleMarkerTests
{
    [Test] static void ambiguous_edges_and_bad_marker_yaw_are_unresolved()
    {
        const ulong id = (1UL << 63) | (1UL << 61) | (2UL << 54);
        var left = new NpcFreeRectangle(id,0,2048,2048,1,[]);
        var right = new NpcFreeRectangle(id+1,2048,2048,2048,1,[]);
        var resolver = new RectangleMarkerResolver(new(new(1,0,0,4096,3,[left,right]),12,(_,_)=>0));
        Check.True(resolver.AreaOf(2048,3000) == null);
        Check.True(resolver.AreaOf(10,10) == null);
        Check.True(resolver.AreaOf(4096,3000) == null);
        var point = new RefreshMarker("a",10,1,3000," -181abc");
        Check.Equal(359,resolver.Resolve(point,false)!.PortalYaw);
        Check.Equal(id+1,resolver.Resolve(point with { X = 3000 },false)!.NavigationId);
        Check.True(resolver.Resolve(point,true) == null);
        foreach (var yaw in new string?[]{null,"?","2147483468"})
            Check.True(resolver.Resolve(point with { Yaw = yaw },false) == null);
    }
}
