using XunXian.Gateway.Transport;
using XunXian.Protocol;
namespace Server;

static class SceneRecoveryTests
{
    [Test] static void recovery_replays_without_lookup_or_duplicate_packets()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            seed = SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>
                {{1,10},{4,24},{5,20},{6,40},{7,1},{8,1},{10,1},{25,1},{26,100},{42,1}});
            var rules = new RecoveryRules(new HashSet<int>{10},(_,_)=>["","","","2","4","5","10"]);
            var unavailable = new RecoveryRules(rules.Levels,(_,_)=>throw new Exception("unexpected lookup"));
            var expected = NaturalRecovery.Apply(seed,9,0,5,rules);
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                scene.Import(seed);
                var m = scene.Enter(1,7);
                var invalid = scene.Recover(m,0,1,9,5,0,rules);
                Check.Equal("ERR invalid recovery input",invalid.Result);
                Check.Equal(0,invalid.Messages.Length);
                Check.Equal(0UL,scene.Revision(m));
                var applied = scene.Recover(m,0,1,9,0,5,rules);
                Check.Equal("OK 1",applied.Result);
                Check.Equal(7,applied.Messages.Length);
                Check.True(applied.Messages.Zip(expected.Messages).All(pair=>WorldNoticeCodec.Encode(pair.First).SequenceEqual(WorldNoticeCodec.Encode(pair.Second))));
                Check.True(expected.Save.SequenceEqual(scene.Snapshot(m)));
                var duplicate = scene.Recover(m,0,1,9,0,5,unavailable);
                Check.Equal("OK 1",duplicate.Result);
                Check.Equal(0,duplicate.Messages.Length);
                Check.Equal("ERR world:OperationConflict",scene.Recover(m,0,1,9,0,5,rules,manaBonus:1).Result);
                Check.Equal("OK 2 4 5 6",scene.Move(m,1,2,4,5,6));
            }
            using var reopened = new SavedScene(dir.FullName,template,1);
            var member = reopened.Enter(1,7);
            var retry = reopened.Recover(member,0,1,9,0,5,unavailable);
            Check.Equal("OK 1",retry.Result);
            Check.Equal(0,retry.Messages.Length);
            Check.Equal(2UL,reopened.Revision(member));
            Check.True(SavedLocation.RelocatePlayerSave(expected.Save,71,9,[4,5,6]).SequenceEqual(reopened.Snapshot(member)));
        }
        finally { dir.Delete(true); }
    }
}
