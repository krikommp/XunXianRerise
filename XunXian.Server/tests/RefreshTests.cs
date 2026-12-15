namespace Server;

static class RefreshTests
{
    const ulong Root = (1UL << 61) | (1UL << 54);
    static readonly NpcFreeRectangle Node = new(Root,0,0,8,1,[]);
    static readonly NpcFreeAttempt Attempt = new("rectangle_bound","found",Root,new(3.1,3.2));
    static readonly NpcDefinition Template = new(6110,2,"sample",5,100);

    [Test] static void refresh_isolated_idempotent_and_rejectable()
    {
        var temp = Directory.CreateTempSubdirectory();
        try
        {
            var scene = new SceneTemplate(71,9,5);
            using var a = new SavedScene(temp.FullName,scene,1);
            using var b = new SavedScene(temp.FullName,scene,2);
            var nav = new NpcFreeNavigation(Node,3,(x,z) => 7);
            var source = new NpcSource(1,2,0);
            Check.Equal(1,a.Refresh.Initialize(source,Template,Attempt,nav,true).RejectedId);
            Check.Equal(0,a.Refresh.Query(1).Length);
            var first = a.Refresh.Initialize(source,Template,Attempt,nav).Object!;
            Check.Equal(2,first.Id);
            Check.Equal(Attempt.Portal, first.Placement.Point);
            Check.Equal(first,a.Refresh.Initialize(source,null,Attempt,null).Object);
            var next = a.Refresh.Initialize(new(2,2,0),Template,Attempt,nav).Object!;
            Check.Equal(new NpcFreePosition(3.75,3.25),next.Placement.Point);
            Check.Equal(first,a.Refresh.Query(1).Single());
            Check.Equal(0,b.Refresh.Query(1).Length);
            Check.Equal(Attempt.Portal,b.Refresh.Initialize(source,Template,Attempt,nav).Object!.Placement.Point);
        }
        finally { temp.Delete(true); }
    }

    [Test] static void mesh_and_rectangle_share_space()
    {
        var scene = new SceneRefreshObjects();
        var source = new NpcSource(3,1,0);
        Check.Equal("mesh_height_unavailable", scene.InitializeMesh(source,Template,1,Attempt.Portal,null).State);
        var first = scene.InitializeMesh(source,Template,1,Attempt.Portal,42).Object!;
        Check.Equal(42d,first.Placement.Height);
        Check.Equal("already_initialized",scene.InitializeMesh(source,Template,1,Attempt.Portal,42).State);
        Check.Equal("occupied_cell_branch_unavailable",scene.InitializeMesh(new(3,2,0),Template,1,Attempt.Portal,42).State);
        var nav = new NpcFreeNavigation(Node,3,(x,z)=>2);
        var second = scene.Initialize(new(3,3,0),Template,Attempt,nav).Object!;
        Check.Equal(new NpcFreePosition(3.75,3.25),second.Placement.Point);
        Check.Equal(2,scene.Query(3).Length);
    }

    [Test] static void refresh_resamples_after_missing_height_and_keeps_origin_on_exhaustion()
    {
        var counts = new Dictionary<NpcFreeCell,int>{{Attempt.Portal.Cell,1}};
        var nav = new NpcFreeNavigation(Node,3,(x,z) => x == 3.75 ? null : 7);
        Check.Equal(new NpcFreePosition(2.25,2.25),RefreshPlacement.Find(nav,Root,Attempt.Portal,counts)!.Point);
        var blocked = nav with { Height = (x,z) => x == 3.1 ? 8 : null };
        Check.Equal("exhausted_keep_origin",RefreshPlacement.Find(blocked,Root,Attempt.Portal,counts)!.Method);
        Check.True(RefreshPlacement.Find(nav,Root,new(8,0),counts) == null);
    }
}
