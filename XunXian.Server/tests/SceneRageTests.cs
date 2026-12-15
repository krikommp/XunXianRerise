namespace Server;

static class SceneRageTests
{
    [Test] static void missing_limit_preserves_revision_and_save()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            scene.Import(SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,1},{33,2}}));
            var member = scene.Enter(1,7);
            var before = scene.Snapshot(member);
            Check.Equal("ERR world:MissingRageLimit",scene.ChangeRage(member,0,1,9,5,2,_=>true).Result);
            Check.Equal(0UL,scene.Revision(member));
            Check.True(before.SequenceEqual(scene.Snapshot(member)));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void rage_change_commits_once_and_only_notifies_ready_viewers()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            byte[] saved;
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                SceneMember Enter(ulong id,float x)
                {
                    var seed = SaveWriter.EncodePlayerSave(id,7,sceneId:71,gzsIndex:9,positionXyz:[x,0,0]);
                    scene.Import(SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,1},{33,2},{9,20},{14,60}}));
                    return scene.Enter(id,7);
                }
                var m = Enter(1,0);
                Enter(2,4); Enter(3,1); Enter(4,5);
                Check.Equal("ERR rage_capacity",scene.ChangeRage(m,0,11,9,-5,1,_=>true).Result);
                Check.Equal(0UL,scene.Revision(m));
                var change = scene.ChangeRage(m,0,11,9,-5,2,id=>id!=3);
                Check.Equal("OK 1",change.Result);
                Check.True(change.Viewers.Order().SequenceEqual(new ulong[]{1,2}));
                Check.True(change.Attribute != null && change.Ratio != null);
                saved = scene.Snapshot(m);
                Check.Equal(15,SaveDocument.Parse(saved).Cells(10)[9]);
                Check.Equal("ERR world:OperationConflict",scene.ChangeRage(m,0,11,9,5,2,_=>true).Result);
            }
            using var reopened = new SavedScene(dir.FullName,template,1);
            var member = reopened.Enter(1,7);
            var retry = reopened.ChangeRage(member,0,11,9,-5,0,_=>throw new Exception());
            Check.Equal("OK 1",retry.Result);
            Check.True(retry.Attribute == null && retry.Ratio == null && retry.Viewers.Length==0);
            Check.True(saved.SequenceEqual(reopened.Snapshot(member)));
        }
        finally { dir.Delete(true); }
    }
}
