using XunXian.Gateway.Transport;
using XunXian.Protocol;
namespace Server;

static class FuryArchiveTests
{
    [Test(RequiresEnvironment = "XX_FURY_ARCHIVE")] static void archive_fury_requires_scroll_only()
    {
        var root = Environment.GetEnvironmentVariable("XX_FURY_ARCHIVE")!;
        if (File.Exists(root)) FuryArchiveFixture.Verify(root);
        Verify(root);
    }

    static void Verify(string root)
    {
        Check.True(KeyIndex.Registered(root,190).Unique(2035));
        Check.True(KeyIndex.RegisteredField(root,190,2035,10)!.AsSpan().SequenceEqual("2048"u8));
        Check.True(KeyIndex.RegisteredField(root,190,2035,20)!.AsSpan().SequenceEqual("33"u8));
        var tables = new FuryTables(ResourceCatalog.Read(root));
        var skill = FurySkill.Load(tables.Row);
        Check.Equal(new FurySkill(33,20,.2,.24,11001,20,1,2,10,1.84),skill);
        Check.Equal("2048",tables.Row(190,2035)![10]);
        Check.True(tables.Row(33,10)!=null);
        var eligibility = new FuryEligibility(new SceneRules(root).Recovery.Levels,tables.Row);
        var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
        seed = SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{1,10},{42,1},{7,10},{33,2},{14,60},{9,0}});
        seed = SavedSkills.GrantPlayerSkills(seed,[2035]).Blob;
        Check.True(!eligibility.Allows(seed));
        var raw = new byte[140];
        System.Buffers.Binary.BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(2),8006);
        raw[4]=1;
        seed = SavedInventory.Seed(seed,[new InventoryUnit(raw).At(1811).WithQuantity(1)],new Dictionary<int,int>{{9,20}});
        Check.True(eligibility.Allows(seed));
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            using var scene=new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(seed);
            var m=scene.Enter(1,7);
            var cast=new SceneFury(m,9,1,skill,eligibility,0);
            Check.True(!cast.Announce(0,2,out _));
            Check.True(cast.Announce(.1,3,out var start));
            Check.Equal("71BF0121001400000014000000",Convert.ToHexString(WorldNoticeCodec.Encode(start!)));
            Check.True(cast.Announce(.2,3,out var duplicate) && duplicate==null);
            var result=cast.Advance(.25,2,_=>true,new HashSet<int>());
            Check.Equal("released",result.Status);
            ulong op=1;
            Check.True(scene.PollRage(m,9,1,11,true,result.Seal!.Until,()=>++op,_=>2,_=>{}));
            Check.Equal(0,scene.ExpireCooldowns(m,20,1).Length);
            Check.Equal(0,scene.ExpireCooldowns(m,20.1,0).Length);
            Check.Equal("71BF0021000000000000000000",Convert.ToHexString(WorldNoticeCodec.Encode(scene.ExpireCooldowns(m,20.1,1).Single())));
            var saved = scene.Snapshot(m);
            Check.Equal(40,SaveDocument.Parse(saved).Cells(10)[9]);
            Check.Equal(11UL,scene.Revision(m));
            scene.Dispose();
            using var reopened = new SavedScene(dir.FullName,new(71,9,4),1);
            var restored = reopened.Enter(1,7);
            Check.Equal(11UL,reopened.Revision(restored));
            Check.True(saved.SequenceEqual(reopened.Snapshot(restored)));
        }
        finally {dir.Delete(true);}
    }
}
