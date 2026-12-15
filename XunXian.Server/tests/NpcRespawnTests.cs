namespace Server;

static class NpcRespawnTests
{
    [Test] static void only_fixed_npc_intervals_are_scheduled()
    {
        var markers=new RefreshMarkers("<Root><Mark><Nodes/></Mark></Root>");
        int Seconds(string min,string max,string scale="",bool still=false) =>
            NpcRowParser.Parse(1,["1","","1",min,max,scale,"1","x","1"],markers,(_,_)=>null,still:still).Row!.RespawnSeconds;
        Check.Equal(600,Seconds(" 600","600 "));
        Check.Equal(0,Seconds("10","20"));
        Check.Equal(0,Seconds("10","10","0"));
        Check.Equal(0,Seconds("10","10",still:true));
    }

    [Test] static void online_occupancy_tracks_move_and_leave()
    {
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            using var scene=new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[10,5,12]));
            var member=scene.Enter(1,7);
            var home=new NpcFreePosition(10,12);
            var npc=scene.Refresh.InitializeMesh(new(1,1,0),new(10,2,"npc",1,100),9,home,4,respawnSeconds:1).Object!;
            NpcFreePosition Cycle(int time)
            {
                Check.True(scene.Refresh.ScheduleRespawn(npc.Id,time));
                Check.True(scene.Refresh.RemoveNpc(npc.Id));
                npc=scene.RespawnDue(time+1,(p,x)=>p with {Point=x}).Single();
                return npc.Placement.Point;
            }
            var offset=new NpcFreePosition(10.75,12.25);
            Check.Equal(offset,Cycle(0));
            Check.True(scene.Move(member,0,1,11,5,12).StartsWith("OK "));
            Check.Equal(home,Cycle(2));
            Check.True(scene.Move(member,1,2,10,5,12).StartsWith("OK "));
            Check.Equal(offset,Cycle(4));
            scene.Leave(member);
            Check.Equal(home,Cycle(6));
        }
        finally {dir.Delete(true);}
    }

    // test_combat_motion.py, frames 591–846. The successor precedes corpse removal.
    [Test] static void collected_drop_only_resets_corpse_deadline()
    {
        var objects=new SceneRefreshObjects();
        var old=objects.InitializeMesh(new(1,1,0),new(10,2,"npc",1,100),9,new(10,12),4,respawnSeconds:10).Object!;
        Check.True(objects.RegisterDeath(old.Id,100,NpcRemains.Loot,new(5,600)));
        Check.True(!objects.ClearDrop(old.Id,99));
        Check.True(objects.ClearDrop(old.Id,106.5));
        Check.True(!objects.ClearDrop(old.Id,109));
        Check.Equal(0,objects.RespawnDue(109.999,[],(_,_)=>null).Length);
        var successor=objects.RespawnDue(110,[],(p,x)=>p with {Point=x}).Single();
        Check.True(successor.Placement.Point!=old.Placement.Point);
        Check.Equal(2,objects.Query(1).Length);
        Check.Equal(0,objects.RemoveDue(111.499));
        Check.Equal(1,objects.RemoveDue(111.5));
        Check.Equal(successor,objects.Query(1).Single());
        Check.True(!objects.ClearDrop(old.Id,112));
    }

    [Test] static void death_timer_survives_removal_and_returns_to_original_point()
    {
        var objects=new SceneRefreshObjects();
        var home=new NpcFreePosition(10,12);
        SpawnResult Spawn()=>objects.InitializeMesh(new(1,1,0),new(10,2,"npc",1,100),9,home,4,respawnSeconds:20);
        var original=Spawn().Object!;
        Check.True(!objects.ScheduleRespawn(original.Id,5,summon:true));
        Check.True(objects.ScheduleRespawn(original.Id,5));
        Check.True(!objects.ScheduleRespawn(original.Id,6));
        Check.True(objects.RemoveNpc(original.Id));
        Check.Equal("already_initialized",Spawn().State);
        Check.Equal(0,objects.Query(1).Length);
        Check.Equal(0,objects.RespawnDue(24.99,[],(_,_)=>null).Length);
        var second=objects.RespawnDue(25,[home],(p,x)=>p with {Point=x}).Single();
        Check.Equal(new NpcFreePosition(10.75,12.25),second.Placement.Point);
        Check.Equal(1,second.Generation);
        Check.True(objects.ScheduleRespawn(second.Id,30));
        Check.True(objects.RemoveNpc(second.Id));
        var third=objects.RespawnDue(50,[],(_,_)=>throw new Exception()).Single();
        Check.Equal(original.Placement,third.Placement);
        Check.Equal(2,third.Generation);
        Check.Equal(3,third.Id);
        Check.Equal(0,objects.RespawnDue(100,[],(_,_)=>null).Length);
    }
}
