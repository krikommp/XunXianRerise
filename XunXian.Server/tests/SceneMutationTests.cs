using System.Buffers.Binary;

namespace Server;

static class SceneMutationTests
{
    static byte[] Seed()
    {
        var save = SaveWriter.EncodePlayerSave(1, 7, sceneId:71, gzsIndex:9, positionXyz:[1,2,3]);
        var raw = new byte[140];
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(2), 40);
        BinaryPrimitives.WriteUInt64LittleEndian(raw.AsSpan(4), 99);
        var item = new InventoryUnit(raw).At(200).WithQuantity(3);
        return SavedInventory.Seed(save, [item], new Dictionary<int,int> { [1] = 6 });
    }

    [Test] static void truncated_save_edit_keeps_last_complete_revision()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            byte[] committed;
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                scene.Import(Seed());
                var m = scene.Enter(1,7);
                Check.Equal("OK 1",scene.MoveItem(m,0,11,200,201,0,10));
                committed = scene.Snapshot(m);
                Check.Equal("OK 2",scene.SetQuestStatus(m,1,12,42,2));
            }
            var log = dir.GetFiles("world.log",SearchOption.AllDirectories).Single();
            using (var stream = log.OpenWrite()) stream.SetLength(stream.Length - 5);
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                var m = scene.Enter(1,7);
                Check.Equal(1UL,scene.Revision(m));
                Check.True(committed.SequenceEqual(scene.Snapshot(m)));
                Check.Equal("OK 2",scene.SetQuestStatus(m,1,12,42,2));
            }
            using var final = new SavedScene(dir.FullName,template,1);
            Check.True(SavedQuests.UpdateStatus(committed,42,2).SequenceEqual(final.Snapshot(final.Enter(1,7))));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void interleaved_changes_and_retries_survive_reopen()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            var seed = Seed();
            byte[] snapshot;
            string item, quest;
            using (var scene = new SavedScene(dir.FullName, template, 1))
            {
                scene.Import(seed);
                var m = scene.Enter(1,7);
                Check.True(scene.Move(m,0,11,4,5,6).StartsWith("OK"));
                item = scene.MoveItem(m,1,12,200,201,0,10);
                Check.True(item.StartsWith("OK"));
                quest = scene.SetQuestStatus(m,2,13,42,2);
                Check.True(quest.StartsWith("OK"));
                Check.True(scene.Move(m,3,14,7,8,9).StartsWith("OK"));
                Check.Equal(4UL, scene.Revision(m));
                snapshot = scene.Snapshot(m);
                var inventory = SavedInventory.Read(snapshot);
                Check.Equal((ushort)201, inventory.Units[99].Position);
                Check.Equal(2, SavedQuests.ReadStatus(snapshot,42));
                var save = SaveDocument.Parse(snapshot);
                Check.True(save.Scalar(1) is 7f && save.Scalar(2) is 8f && save.Scalar(3) is 9f);
            }

            using var reopened = new SavedScene(dir.FullName, template, 1);
            var resumed = reopened.Enter(1,7);
            Check.True(snapshot.SequenceEqual(reopened.Snapshot(resumed)));
            Check.Equal(item, reopened.MoveItem(resumed,1,12,200,201,0,10));
            Check.Equal(quest, reopened.SetQuestStatus(resumed,2,13,42,2));
            Check.True(reopened.MoveItem(resumed,1,12,200,202,0,10).StartsWith("ERR"));
            Check.True(reopened.SetQuestStatus(resumed,2,13,42,3).StartsWith("ERR"));
            Check.True(reopened.SetQuestStatus(resumed,4,12,42,3).StartsWith("ERR"));
            Check.True(reopened.MoveItem(resumed,3,15,201,202,0,10).StartsWith("ERR"));
            Check.Equal(4UL, reopened.Revision(resumed));
            Check.True(snapshot.SequenceEqual(reopened.Snapshot(resumed)));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void invalid_changes_preserve_snapshot_and_revision()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new SceneTemplate(71,9,4),1);
            scene.Import(Seed());
            var m = scene.Enter(1,7);
            var before = scene.Snapshot(m);
            Check.True(scene.MoveItem(m,0,1,201,202,0,10).StartsWith("ERR"));
            Check.True(scene.SetQuestStatus(m,0,2,42,4).StartsWith("ERR"));
            Check.Equal(0UL, scene.Revision(m));
            Check.True(before.SequenceEqual(scene.Snapshot(m)));
            Check.True(scene.SetQuestStatus(m,0,3,42,1).StartsWith("OK"));
            Check.Equal(1UL, scene.Revision(m));
        }
        finally { dir.Delete(true); }
    }
}
