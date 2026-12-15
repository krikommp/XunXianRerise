namespace Server;

static class AppearanceFailureTests
{
    [Test] static void short_resource_rows_do_not_stop_scene()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            string PathOf(string name) => Path.Combine(dir.FullName,name+".txt");
            File.WriteAllText(PathOf("index_list"),"hdr\nmodel\t141\tmodels\t1\t1\t0\t1*0*4\nitem\t41\titems\t0\t1\t0\t0\n");
            File.WriteAllText(PathOf("models"),"hdr\nshort\t5\nvalid\t6\t1*2*3*4*5*6*7*8\n");
            File.WriteAllText(PathOf("items"),"hdr\n40\tshort\n");
            byte[] Seed(ulong id,int model) => SaveWriter.EncodePlayerSave(id,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3],safeAtbs:new Dictionary<int,int>{{0,model}});
            var raw = new byte[140];
            raw[2]=40; raw[4]=1; raw[14]=1;
            var gear = new InventoryUnit(raw).At(1800).WithQuantity(1);
            var equipped = SavedInventory.Seed(Seed(2,6),[gear],new Dictionary<int,int>{{9,20}});
            var replies = SceneWorkerTests.Run(dir.FullName,dir.FullName,
                "import "+Convert.ToBase64String(Seed(1,5)),"enter 1 7",
                "import "+Convert.ToBase64String(equipped),"enter 2 7",
                "import "+Convert.ToBase64String(Seed(3,6)),"enter 3 7",
                "appearance 3 1 1","appearance 3 1 2","appearance 3 1 3");
            Check.Equal("ERR malformed",replies[7]);
            Check.Equal("ERR malformed",replies[8]);
            Check.Equal("OK 1 2 3 4 5 6 7 8",replies[9]);
        }
        finally { dir.Delete(true); }
    }

    [Test] static void unavailable_models_do_not_stop_scene()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\nmodel\t141\tmissing\t1\t1\t0\t1*0*4\n");
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3],safeAtbs:new Dictionary<int,int>{{0,5}});
            var replies = SceneWorkerTests.Run(dir.FullName,dir.FullName,"import "+Convert.ToBase64String(seed),"enter 1 7","appearance 1 1 1","snapshot 1 1");
            Check.Equal("ERR world_io",replies[3]);
            Check.True(seed.SequenceEqual(SceneWorkerTests.Snapshot(replies[4])));
        }
        finally { dir.Delete(true); }
    }
}
