namespace Server;

static class SavedSceneTests
{
    static byte[] Seed(ulong id) => SavedPlayerState.UpdateAttributes(
        SaveWriter.EncodePlayerSave(id, 7, sceneId:71, gzsIndex:9, positionXyz:[1,2,3]),
        new Dictionary<int,int>{{7,120}});

    [Test] static void independent_instances_and_replayed_save_location()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            using var second = new SavedScene(dir.FullName, template, 2);
            second.Import(Seed(1));
            var other = second.Enter(1,7);
            byte[] moved;
            using (var first = new SavedScene(dir.FullName, template, 1))
            {
                first.Import(Seed(1));
                first.Import(Seed(2));
                var player = first.Enter(1,7);
                var peer = first.Enter(2,7);
                Check.Equal(2, first.Nearby(player).Length);
                Check.Equal(1, second.Nearby(other).Length);
                bool rejected = false;
                try { first.Snapshot(other); } catch (InvalidOperationException) { rejected = true; }
                Check.True(rejected);
                Check.Equal("OK 1 11.5 3 -8", first.Move(player,0,1,11.5f,3,-8));
                Check.Equal(1, first.Nearby(peer).Length);
                moved = first.Snapshot(player);
                Check.True(moved.SequenceEqual(SavedLocation.RelocatePlayerSave(Seed(1),71,9,[11.5f,3,-8])));
                Check.True(second.Snapshot(other).SequenceEqual(Seed(1)));
                Check.Equal("ERR world:RevisionConflict", first.Move(player,0,2,1,2,3));
                Check.True(moved.SequenceEqual(first.Snapshot(player)));
                first.Leave(player);
            }
            using var reopened = new SavedScene(dir.FullName, template, 1);
            var resumed = reopened.Enter(1,7);
            Check.Equal(2UL, resumed.Generation);
            Check.Equal(1UL, reopened.Revision(resumed));
            Check.Equal("OK 1 11.5 3 -8", reopened.Move(resumed,0,1,11.5f,3,-8));
            Check.True(moved.SequenceEqual(reopened.Snapshot(resumed)));
            Check.Equal("OK 2 1 2 3", reopened.Move(resumed,1,2,1,2,3));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void failed_import_keeps_original_seed()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new SceneTemplate(71,9,4),1);
            scene.Import(Seed(1));
            bool rejected = false;
            try { scene.Import(SavedLocation.RelocatePlayerSave(Seed(1),71,9,[7,8,9])); }
            catch (IOException) { rejected = true; }
            Check.True(rejected);
            Check.True(Seed(1).SequenceEqual(scene.Snapshot(scene.Enter(1,7))));
        }
        finally { dir.Delete(true); }
    }
}
