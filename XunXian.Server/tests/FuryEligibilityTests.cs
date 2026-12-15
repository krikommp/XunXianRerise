namespace Server;

static class FuryEligibilityTests
{
    [Test] static void payment_rechecks_current_equipment()
    {
        var root=Environment.GetEnvironmentVariable("XX_FURY_ROOT");
        var career=new string[14]; career[12]="8911*8006"; career[13]="2035";
        if(root!=null) career=ResourceCatalog.Read(root).ReadScheduleRows(153,1,1).Single(r=>r.EventId==1).Cells.ToArray();
        var group=new string[11]; group[10]="3072";
        IReadOnlyList<string>? Row(int t,int k)
        {
            if(t==153) return k==1?career:null;
            if(t==190) return group;
            var cells=Enumerable.Repeat("",43).ToArray();
            cells[2]=k switch {8911=>"100",8006=>"101",_=>"200"};
            return cells;
        }
        var rules=new FuryEligibility(new HashSet<int>{10},Row);
        var seed=SavedPlayerState.UpdateAttributes(SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]),new Dictionary<int,int>{{1,10},{42,1},{7,10},{33,2},{14,60},{9,0}});
        InventoryUnit Gear(int key,ushort slot,byte wear)
        {
            var raw=new byte[140];raw[2]=(byte)(key&255);raw[3]=(byte)(key>>8);raw[4]=raw[2];raw[14]=wear;
            return new InventoryUnit(raw).At(slot).WithQuantity(1);
        }
        byte[] Equipped(byte wear)=>SavedInventory.Seed(seed,[Gear(8911,1810,wear),Gear(8006,1811,0)],new Dictionary<int,int>{{1,6},{9,20}});
        Check.True(!rules.Allows(Equipped(1)));
        byte[] Learned(byte wear)=>SavedSkills.GrantPlayerSkills(Equipped(wear),[2035]).Blob;
        Check.True(!rules.Allows(Learned(0)));
        Check.True(!rules.Allows(SavedPlayerState.UpdateAttributes(Learned(1),new Dictionary<int,int>{{42,2}})));
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            using var scene=new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(Learned(1));
            var m=scene.Enter(1,7);
            Check.True(rules.Allows(scene.Snapshot(m)));
            var skill=new FurySkill(7,50,.2,.24,11001,20,1,2,10,1.84);
            var cast=new SceneFury(m,9,2,skill,rules,0);
            string Step(double now)=>cast.Advance(now,2,_=>true,new HashSet<int>()).Status;
            Check.Equal("awaiting_announcement",Step(0));
            Check.True(cast.Announce(0,3,out _));
            Check.Equal("waiting",Step(.1));
            Check.Equal("OK 1",scene.Equip(m,0,1,1810,200,Row));
            Check.Equal("interrupted",Step(.2));
            Check.Equal("OK 2",scene.Equip(m,1,3,200,1810,Row));
            cast=new SceneFury(m,9,4,skill,rules,51);
            Check.True(!cast.Announce(51,3,out _));
            Check.Equal(1,scene.ExpireCooldowns(m,51,1).Length);
            Check.True(cast.Announce(51,3,out _));
            Check.Equal("deferred",cast.Advance(51.21,1,_=>true,new HashSet<int>()).Status);
            Check.Equal(2UL,scene.Revision(m));
            try { cast.Advance(51.25,2,_=>true,Enumerable.Range(1,100).ToHashSet()); throw new Exception("expected full state table"); }
            catch (InvalidOperationException e) when (e.Message=="player state table full") { }
            Check.Equal("OK 3",cast.LastPayment!.Result);
            Check.True(cast.LastPayment.Attribute!=null && cast.LastPayment.Ratio!=null);
            var release=cast.Advance(51.25,2,_=>true,new HashSet<int>{1});
            Check.Equal("released",release.Status);
            Check.Equal(2,release.Seal!.Serial);
            Check.True(release.Payment==null);
            ulong op=4;
            Check.True(scene.PollRage(m,9,1,62,true,release.Seal.Until,()=>++op,_=>2,_=>{}));
            Check.Equal(40,SaveDocument.Parse(scene.Snapshot(m)).Cells(10)[9]);
            Check.Equal(13UL,scene.Revision(m));
        }
        finally {dir.Delete(true);}
    }
}
