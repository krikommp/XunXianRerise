namespace Server;

static class FirstNpcDispatchTests
{
    static readonly NpcMarker[] Points = [new(1,new(1,1)),new(2,new(2,2)),new(3,new(3,3))];

    [Test] static void positive_distance_draws_are_per_attempt()
    {
        const ulong id = (1UL<<63)|(1UL<<61)|(1UL<<54);
        var nav = new NpcFreeNavigation(new(id,0,0,4096,1,[]),12,(_,_)=>1);
        var xml = new RefreshMarkers("<Root><Mark><Nodes><value><Pos>{10,0,10}</Pos><Yaw>0</Yaw></value></Nodes></Mark></Root>");
        var row = NpcRowParser.Parse(1,["","","6110","","","","2","","0","3"],xml,
            new RectangleMarkerResolver(nav).Resolve,withDirections:true).Row!;
        var plan = FirstNpcDispatch.Plan(1,[row],[1,2],[],[0,450],nav);
        Check.Equal(new NpcFreePosition(10,7),plan[0].Marker!.Portal);
        Check.Equal(new NpcFreePosition(13,10),plan[1].Marker!.Portal);
        var scene = new SceneRefreshObjects();
        var defs = new NpcDefinitions(ResourceCatalog.Read(Check.ResourceRoot));
        bool failed = false;
        try { FirstNpcDispatch.Run(scene,defs,nav,1,[row],[1,2],[],[0]); }
        catch (ArgumentException) { failed = true; }
        Check.True(failed);
        Check.Equal(0,scene.Query(1).Length);
    }

    [Test] static void draw_order_across_rows()
    {
        var picks = FirstNpcDispatch.Plan(7,[new(10,3,false,[11,22],Points),new(11,1,true,[33],Points)], [3,0,2,7],[5]);
        Check.True(picks.Select(x=>x.Template).SequenceEqual([22,11,11,33]));
        Check.True(picks.Select(x=>x.Ordinal).SequenceEqual(new int?[]{1,2,0,2}));
        Check.True(picks.Select(x=>x.Marker!.Portal.X).SequenceEqual([2d,1d,3d,1d]));
        Check.Equal(new NpcSource(7,11,0),picks.Last().Source);
    }

    [Test] static void bad_draws_prevent_partial_registration()
    {
        var objects = new SceneRefreshObjects();
        var defs = new NpcDefinitions(ResourceCatalog.Read(Check.ResourceRoot));
        var nav = new NpcFreeNavigation(new(1,0,0,8,1,[]),3,(x,z)=>0);
        foreach (int[] draws in new int[][]{[1],[1,2,3],[1,-1]})
        {
            bool failed = false;
            try { FirstNpcDispatch.Run(objects,defs,nav,7,[new(10,2,false,[6110],Points)],draws,[]); }
            catch (ArgumentException) { failed = true; }
            Check.True(failed);
            Check.Equal(0,objects.Query(7).Length);
        }
    }
}
