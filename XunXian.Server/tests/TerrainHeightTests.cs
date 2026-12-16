namespace Server;

static class TerrainHeightTests
{
    internal static byte[] Plane()
    {
        using var stream = new MemoryStream();
        using var w = new BinaryWriter(stream);
        w.Write(100);
        for (int x = 0; x < 16; x++)
        for (int z = 0; z < 16; z++)
        {
            w.Write(x); w.Write(z);
            bool present = x < 2 && z == 0;
            w.Write(present ? 65536 : 0);
            if (!present) continue;
            for (int i = 0; i < 256; i++)
            for (int j = 0; j < 256; j++) w.Write((float)(2*(256*x+i)+3*j));
        }
        return stream.ToArray();
    }

    [Test] static void rectangle_files_to_npc_across_tile_boundary()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            const ulong id = (1UL<<63) | (1UL<<61) | (1UL<<54);
            string PathOf(string name) => Path.Combine(dir.FullName,name);
            using (var w = new BinaryWriter(File.Create(PathOf("recttree.drt"))))
            {
                w.Write("drt"u8); w.Write(id); w.Write(0); w.Write((ushort)4096); w.Write((ushort)1);
            }
            File.WriteAllText(PathOf("sitelist.txt"),"-1 12\n");
            File.WriteAllBytes(PathOf("height.float"), Plane());
            var nav = RectangleNavigation.Load(dir.FullName);
            Check.Equal(12,nav.Depth);
            var scene = new SceneRefreshObjects();
            var npc = new NpcDefinition(6110,3585,"sample",1,100);
            var attempt = new NpcFreeAttempt("rectangle_bound","found",id,new(255.5,2.25));
            var result = scene.Initialize(new(1,1,0),npc,attempt,nav);
            Check.Equal(517.75,result.Object!.Placement.Height);
            var missing = attempt with { Portal = new(255.5,255.5) };
            Check.Equal("terrain_height_unavailable",scene.Initialize(new(1,2,0),npc,missing,nav).State);
            Check.Equal(1,scene.Query(1).Length);
        }
        finally { dir.Delete(true); }
    }

    [Test] static void terrain_rejects_invalid_headers_truncation_and_trailing_bytes()
    {
        var data = Plane();
        foreach (var invalid in new byte[][] { data[..12],data[..30],data[..^1],[..data,0],new byte[4] })
        {
            try { TerrainHeight.Decode(invalid); }
            catch (InvalidDataException) { continue; }
            throw new Exception("invalid terrain accepted");
        }
    }
}
