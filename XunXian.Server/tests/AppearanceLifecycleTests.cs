using static Server.SceneWorkerTests;
namespace Server;

static class AppearanceLifecycleTests
{
    [Test] static void appearance_follows_equipment_radius_and_generation()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var root = dir.FullName;
            void Put(string name,string text) => File.WriteAllText(Path.Combine(root,name+".txt"),text);
            Put("index_list","hdr\nitem\t41\titems\t0\t1\t0\t0\nmodel\t141\tmodels\t1\t1\t0\t1*0*4\n");
            Put("models","hdr\nmodel\t5\t1*2*3*4*5*6*7*8\n");
            var cells = Enumerable.Repeat("",43).ToArray();
            cells[0]="40"; cells[2]="200"; cells[5]="91"; cells[42]="1";
            Put("items","hdr\n"+string.Join('\t',cells)+"\n");
            byte[] Seed(ulong id,float x) => SaveWriter.EncodePlayerSave(id,7,sceneId:71,gzsIndex:9,positionXyz:[x,0,0],safeAtbs:new Dictionary<int,int>{{0,5}});
            var raw = new byte[140];
            raw[2]=40; raw[4]=99; raw[14]=4;
            var seed = SavedInventory.Seed(Seed(1,0),[new InventoryUnit(raw).At(200).WithQuantity(1)],new Dictionary<int,int>{{1,6},{9,20}});
            const string visible = "OK 91 2 3 4 5 6 7 8", hidden = "ERR world:NotVisible";
            var first = Run(root,root,"import "+Convert.ToBase64String(seed),"import "+Convert.ToBase64String(Seed(2,4)),
                "enter 1 7","enter 2 7","appearance 2 1 1","equip 1 1 0 9 200 9","appearance 1 1 1","appearance 2 1 1",
                "move 2 1 0 11 4.01 0 0","appearance 2 1 1","move 2 1 1 12 4 0 0","appearance 2 1 1","leave 1 1","appearance 2 1 1");
            Check.Equal("OK 1 2 3 4 5 6 7 8",first[5]);
            Check.Equal("OK 1",first[6]);
            foreach (int i in new[]{7,8,12}) Check.Equal(visible,first[i]);
            Check.Equal(hidden,first[10]); Check.Equal(hidden,first[14]);
            var second = Run(root,root,"enter 2 7","appearance 2 2 1","enter 1 7","appearance 2 1 1","appearance 2 2 1");
            Check.Equal(hidden,second[2]); Check.Equal("ERR world:StaleSession",second[4]); Check.Equal(visible,second[5]);
        }
        finally { dir.Delete(true); }
    }
}
