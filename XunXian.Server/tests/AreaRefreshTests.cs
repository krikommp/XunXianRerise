namespace Server;

static class AreaRefreshTests
{
    [Test] static void ambiguous_or_missing_refresh_never_resolves_markers()
    {
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\narea\t121\tarea\t1\t1\t0\t1*0*1\n");
            File.WriteAllText(Path.Combine(dir.FullName,"area.txt"),"hdr\nA\t3000\tzone\nB\t3001\tother\nC\t3001\tzone\n");
            var folder=dir.CreateSubdirectory("server/area_refresh");
            const string row="4\tportal\t2603\t600\t600\t\t1\tgate\t0\t0\n";
            File.WriteAllText(Path.Combine(folder.FullName,"zone.txt"),"hdr\n"+row+row);
            var catalog=ResourceCatalog.Read(dir.FullName);
            var marks=new RefreshMarkers("<Root><Mark><Nodes><value><Alias>gate</Alias><Pos>{1,2,3}</Pos><Yaw>0</Yaw></value></Nodes></Mark></Root>");
            string Status(int area,int refresh)=>AreaRefreshTable.Resolve(catalog,area,refresh,marks,(_,_)=>throw new Exception("unexpected placement")).Status;
            Check.Equal("missing_refresh_id",Status(3000,5));
            Check.Equal("ambiguous_refresh_id",Status(3000,4));
            Check.Equal("area_duplicate_key",Status(3001,4));
            Check.Equal("area_missing_key",Status(3002,4));
            File.WriteAllText(Path.Combine(folder.FullName,"zone.txt"),"hdr\n"+row+"bad\t\"two\nlines\"\n"+row);
            var batch=AreaRefreshTable.ReadAll(catalog,3000,marks,(p,_)=>new NpcMarker(1,new(p.X,p.Z)));
            Check.Equal("ok",batch.Status);
            Check.True(batch.Entries.Select(e=>e.Line).SequenceEqual([2,4,5]));
            Check.True(batch.Entries.Select(e=>e.Key).SequenceEqual(new int?[]{4,null,4}));
            Check.Equal("unverified_refresh_key",batch.Entries[1].Result.Status);
            Check.True(batch.Entries[0].Result.Row!=null && batch.Entries[2].Result.Row!=null);
        }
        finally {dir.Delete(true);}
    }
}
