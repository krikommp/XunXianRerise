using System.Buffers.Binary;
using static Server.SceneWorkerTests;

namespace Server;

static class SceneEquipmentTests
{
    static InventoryUnit Gear(ulong id, ushort position, byte flags = 0)
    {
        var raw = new byte[140];
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(2),40);
        BinaryPrimitives.WriteUInt64LittleEndian(raw.AsSpan(4),id);
        raw[14] = 4;
        raw[20] = flags;
        return new InventoryUnit(raw).At(position).WithQuantity(1);
    }

    [Test] static void equipment_binds_swaps_and_retries_without_item_table()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var directory = dir.CreateSubdirectory("scene").FullName;
            var root = dir.CreateSubdirectory("resources").FullName;
            var table = Path.Combine(root,"items.txt");
            var row = new string[43];
            row[0] = "40";
            row[2] = "200";
            row[42] = "1";
            var types = string.Join("*",Enumerable.Repeat("3",row.Length));
            File.WriteAllText(Path.Combine(root,"index_list.txt"),$"hdr\nitems\t41\titems\t0\t1\t0\t{types}\n");
            File.WriteAllText(table,"hdr\n" + string.Join("\t",row) + "\n");

            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            seed = SavedInventory.Seed(seed,[Gear(99,200),Gear(100,1800)],new Dictionary<int,int> { [1] = 6, [9] = 20 });
            const string enter = "enter 1 7", snapshot = "snapshot 1 1";
            var first = Run(directory,root,"import " + Convert.ToBase64String(seed),enter,
                "equip 1 1 0 11 200 9",snapshot,
                "equip 1 1 1 12 200 1801",snapshot,
                "equip 1 1 1 13 1800 201",snapshot);
            Check.Equal("OK",first[1]);
            Check.Equal("OK 1 0",first[2]);
            Check.Equal("OK 1",first[3]);
            var swapped = Snapshot(first[4]);
            var units = SavedInventory.Read(swapped).Units;
            Check.True(units[99].Raw.SequenceEqual(Gear(99,1800,8).Raw));
            Check.True(units[100].Raw.SequenceEqual(Gear(100,200).Raw));
            Check.Equal("ERR world:InvalidEquipmentMove",first[5]);
            Check.True(swapped.SequenceEqual(Snapshot(first[6])));
            Check.Equal("OK 2",first[7]);
            var saved = Snapshot(first[8]);
            units = SavedInventory.Read(saved).Units;
            Check.True(units[99].Raw.SequenceEqual(Gear(99,201,8).Raw));
            Check.True(units[100].Raw.SequenceEqual(Gear(100,200).Raw));

            File.Delete(table);
            var reopened = Run(directory,root,enter,"snapshot 1 2","equip 1 2 0 11 200 9","snapshot 1 2");
            Check.Equal("OK 2 2",reopened[1]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[2])));
            Check.Equal("OK 1",reopened[3]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[4])));
        }
        finally { dir.Delete(true); }
    }
}
