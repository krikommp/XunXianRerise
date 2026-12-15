using static Server.SceneWorkerTests;
namespace Server;

static class ScenePreviewTests
{
    [Test] static void preview_and_gear_stats_are_separate_read_only_projections()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var root = dir.FullName;
            var item = Path.Combine(root,"item.txt");
            File.WriteAllText(Path.Combine(root,"index_list.txt"),"hdr\nitem\t41\titem\t0\t1\t0\t0\n");
            var cells = Enumerable.Repeat("",43).ToArray();
            cells[0]="40"; cells[2]="200";
            for (int i=19;i<=24;i++) cells[i]=i.ToString();
            File.WriteAllText(item,"hdr\n"+string.Join('\t',cells)+"\n");
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3],safeAtbs:new Dictionary<int,int>{{1,10}});
            var preview = "OK "+Convert.ToBase64String(CharacterPreview.Encode(seed));
            byte[] raw = new byte[140];
            raw[2]=40; raw[4]=99; raw[14]=1;
            seed = SavedInventory.Seed(seed,[new InventoryUnit(raw).At(200).WithQuantity(1)],new Dictionary<int,int>{{1,6},{9,20}});
            const string zero="OK 0=0 1=0 2=0 3=0 14=0 15=0", worn="OK 0=22 1=21 2=24 3=23 14=19 15=20";
            var first=Run(root,root,"import "+Convert.ToBase64String(seed),"enter 1 7","preview 1 1","gear-stats 1 1","equip 1 1 0 11 200 9","preview 1 1","gear-stats 1 1");
            Check.Equal(preview,first[3]); Check.Equal(zero,first[4]); Check.Equal("OK 1",first[5]);
            Check.Equal(preview,first[6]); Check.Equal(worn,first[7]);
            File.Move(item,item+".saved");
            var missing=Run(root,root,"enter 1 7","gear-stats 1 2","preview 1 2");
            Check.Equal("OK 2 1",missing[1]); Check.Equal("ERR world_io",missing[2]); Check.Equal(preview,missing[3]);
            File.Move(item+".saved",item);
            var next=Run(root,root,"enter 1 7","gear-stats 1 3","equip 1 3 1 12 1800 200","preview 1 3","gear-stats 1 3");
            Check.Equal("OK 3 1",next[1]); Check.Equal(worn,next[2]); Check.Equal("OK 2",next[3]);
            Check.Equal(preview,next[4]); Check.Equal(zero,next[5]);
        }
        finally { dir.Delete(true); }
    }
}
