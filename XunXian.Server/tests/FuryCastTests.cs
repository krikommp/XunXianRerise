namespace Server;

static class FuryCastTests
{
    static readonly FurySkill Skill = new(7,50,0.2,0.24,11001,20,1,2,10,1.84);

    [Test] static void full_slots_retry_only_release_and_run_ten_ticks()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            scene.Import(SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,1},{33,2},{9,0},{14,60}}));
            var m = scene.Enter(1,7);
            var cast = new FuryCast(Skill,0);
            var occupied = Enumerable.Range(1,100).ToHashSet();
            var slots = new StateSlots();
            ulong op = 0;
            int capacity = 1;
            string Step(double now) => cast.Advance(now,()=>true,amount=>scene.ChangeRage(m,scene.Revision(m),++op,9,amount,capacity,_=>true).Result.StartsWith("OK "),slots,occupied,m.Rage);
            Check.Equal("waiting",Step(0.19));
            Check.Equal("deferred",Step(0.2));
            capacity=2;
            Check.Equal("paid",Step(0.21));
            try { Step(0.24); throw new Exception("full state table accepted"); }
            catch (InvalidOperationException e) when (e.Message == "player state table full") { }
            Check.True(cast.Paid && cast.Seal == null && m.Rage.FuryTick == null);
            Check.Equal(100,slots.Cursor);
            occupied.Remove(2);
            Check.Equal("released",Step(1));
            Check.Equal("released",Step(2));
            Check.Equal(new FurySeal(11001,2,11,1.84),cast.Seal!);
            Check.Equal(1UL,scene.Revision(m));
            Check.True(scene.PollRage(m,9,1,12,true,cast.Seal!.Until,()=>++op,_=>2,_=>{}));
            Check.Equal(11UL,scene.Revision(m));
            Check.Equal(40,SaveDocument.Parse(scene.Snapshot(m)).Cells(10)[9]);
            Check.True(m.Rage.FuryTick==null);
        }
        finally { dir.Delete(true); }
    }

    [Test] static void lost_eligibility_interrupts_before_gain()
    {
        var cast = new FuryCast(Skill,0);
        foreach(bool eligible in new[]{false,true})
            Check.Equal("interrupted",cast.Advance(1,()=>eligible,_=>throw new Exception(),new(),new HashSet<int>(),new()));
        Check.True(!cast.Paid && cast.Seal==null);
    }
}
