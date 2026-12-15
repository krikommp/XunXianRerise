using System.Buffers.Binary;
using static Server.SceneWorkerTests;

namespace Server;

static class SceneGameplayTests
{
    static InventoryUnit Stack(ulong id, ushort position, ushort quantity)
    {
        var raw = new byte[140];
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(2), 40);
        BinaryPrimitives.WriteUInt64LittleEndian(raw.AsSpan(4), id);
        return new InventoryUnit(raw).At(position).WithQuantity(quantity);
    }

    [Test] static void interleaved_gameplay_replays_and_retries_without_item_table()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var directory = dir.CreateSubdirectory("scene").FullName;
            var root = dir.CreateSubdirectory("resources").FullName;
            var table = Path.Combine(root,"items.txt");
            var types = string.Join("*",Enumerable.Repeat("3",35));
            File.WriteAllText(Path.Combine(root,"index_list.txt"),$"hdr\nitems\t41\titems\t0\t1\t0\t{types}\n");
            var row = new int[35];
            row[0] = 40;
            row[34] = 6;
            File.WriteAllText(table,"hdr\n" + string.Join("\t",row) + "\n");

            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            seed = SavedInventory.Seed(seed,[Stack(99,200,5),Stack(100,201,4)],new Dictionary<int,int> { [1] = 6 });
            const string enter = "enter 1 7";
            var first = Run(directory,root,"import " + Convert.ToBase64String(seed),enter,
                "quest-add 1 1 0 11 300 123 15",
                "item 1 1 1 12 200 201 0",
                "quest 1 1 2 13 300 1",
                "skill 1 1 3 14 87 3",
                "quest-progress 1 1 4 15 300 2 100",
                "snapshot 1 1",
                "quest-remove 1 1 5 16 300",
                "snapshot 1 1");
            Check.Equal("OK",first[1]);
            Check.Equal("OK 1 0",first[2]);
            for (int revision = 1; revision <= 5; revision++)
                Check.Equal($"OK {revision}",first[revision + 2]);
            var active = Snapshot(first[8]);
            var units = SavedInventory.Read(active).Units;
            Check.True(units[99].Raw.SequenceEqual(Stack(99,200,3).Raw));
            Check.True(units[100].Raw.SequenceEqual(Stack(100,201,6).Raw));
            var quest = SavedQuests.ReadUnits(active)[300];
            Check.Equal(123UL,quest.OnlyId);
            Check.Equal((byte)15,quest.Timeout);
            Check.Equal((ushort)100,quest.Progress[2]);
            Check.Equal(1,SavedQuests.ReadStatus(active,300));
            Check.Equal(3,SavedSkills.ReadPlayerSkills(active)[87]);
            Check.Equal("OK 6",first[9]);
            var saved = Snapshot(first[10]);
            Check.True(SavedQuests.RemoveUnit(active,300).SequenceEqual(saved));

            File.Delete(table);
            var reopened = Run(directory,root,enter,"snapshot 1 2",
                "item 1 2 1 12 200 201 0",
                "quest-progress 1 2 4 15 300 2 100",
                "item 1 2 6 17 200 201 0",
                "snapshot 1 2",
                "quest 1 2 6 17 300 2");
            Check.Equal("OK 2 6",reopened[1]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[2])));
            Check.Equal("OK 2",reopened[3]);
            Check.Equal("OK 5",reopened[4]);
            Check.Equal("ERR world_io",reopened[5]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[6])));
            Check.Equal("OK 7",reopened[7]);
        }
        finally { dir.Delete(true); }
    }
}
