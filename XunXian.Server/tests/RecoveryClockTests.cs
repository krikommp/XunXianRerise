namespace Server;

static class RecoveryClockTests
{
    static readonly RecoveryRules Rules = new(new HashSet<int>{10},(_,_)=>["","","","2","4","5","10"]);
    static byte[] Seed(ulong id) => SavedPlayerState.UpdateAttributes(
        SaveWriter.EncodePlayerSave(id,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]),
        new Dictionary<int,int>{{1,10},{4,24},{5,20},{6,40},{7,1},{8,1},{10,1},{42,1}});

    [Test] static void staggered_recovery_retries_without_partial_commit()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(Seed(1)); scene.Import(Seed(2));
            var a = scene.Enter(1,7);
            var b = scene.Enter(2,7);
            RecoveryReceipt Poll(SceneMember m,long frame,int slots) => scene.PollRecovery(m,1,(ushort)m.Id,frame,slots,Rules,new());
            Check.Equal("OK primed",Poll(a,50,0).Result);
            Check.Equal("OK primed",Poll(b,50,0).Result);
            Check.Equal("OK waiting",Poll(a,73,4).Result);
            Check.Equal("ERR recovery_capacity",Poll(b,73,3).Result);
            Check.Equal(0UL,scene.Revision(b));
            Check.True(scene.Snapshot(b).SequenceEqual(Seed(2)));
            Check.Equal(4,Poll(b,73,4).Messages.Length);
            Check.Equal("OK waiting",Poll(b,74,4).Result);
            Check.Equal(4,Poll(a,74,4).Messages.Length);
            Check.Equal(1UL,scene.Revision(b));
            Check.Equal(1UL,scene.Revision(a));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void no_change_and_revival_do_not_accumulate_recovery()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(Seed(1));
            var m = scene.Enter(1,7);
            RecoveryReceipt Poll(long frame,bool waiting=false) => scene.PollRecovery(m,1,1,frame,10,Rules,new(AwaitingRevival:waiting));
            Check.Equal("OK primed",Poll(0).Result);
            Check.Equal("OK unchanged",Poll(24).Result);
            Check.Equal("OK waiting",Poll(24).Result);
            Check.Equal("OK primed",Poll(374,true).Result);
            Check.Equal("OK unchanged",Poll(399).Result);
            Check.Equal(0UL,scene.Revision(m));
            Check.Equal("OK 1",Poll(449).Result);
            Check.Equal(15,SaveDocument.Parse(scene.Snapshot(m)).Cells(10)[7]);
            scene.Leave(m);
            m = scene.Enter(1,7);
            Check.Equal("OK primed",Poll(3000).Result);
            Check.Equal(1UL,scene.Revision(m));
        }
        finally { dir.Delete(true); }
    }
}
