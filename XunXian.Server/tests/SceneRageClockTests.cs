namespace Server;

static class SceneRageClockTests
{
    [Test] static void committed_deadlines_survive_backpressure_and_publish_failure()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            scene.Import(SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,1},{33,2},{9,20},{14,60}}));
            var m = scene.Enter(1,7);
            ulong op=0;
            int slots=4;
            bool Poll(double now,bool fail=false) => scene.PollRage(m,25,1,now,false,8,()=>++op,_=>slots,_=>
            {
                if (fail) throw new IOException("notification");
                slots-=2;
            });
            int Rage() => SaveDocument.Parse(scene.Snapshot(m)).Cells(10)[9];
            Check.True(Poll(0));
            scene.StartFury(m,7,0.5,4);
            Check.True(!Poll(8));
            Check.Equal(9,Rage());
            slots=4;
            try { Poll(8,true); throw new Exception("expected notification failure"); }
            catch (IOException e) when (e.Message=="notification") { }
            Check.Equal(13,Rage());
            Check.True(Poll(8));
            Check.Equal(17,Rage());
            Check.Equal(4UL,scene.Revision(m));
            scene.Leave(m);
            m=scene.Enter(1,7);
            Check.True(Poll(100));
            Check.Equal(17,Rage());
        }
        finally { dir.Delete(true); }
    }
}
