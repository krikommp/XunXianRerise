using System.Formats.Tar;
using System.IO.Compression;
namespace Server;

static class DoorArchiveTests
{
    [Test(RequiresEnvironment="XX_DYNAMIC_ARCHIVE")]
    static void longmen_door_is_instance_local() =>
        Verify("fb_longmenshuifu","030c7",2000,1,2036,"lmsf_hbsf_men1_dlmsf_hbsf",16,17);

    [Test(RequiresEnvironment="XX_DYNAMIC_ARCHIVE")]
    static void trade_door_is_instance_local() =>
        Verify("fb_duikang04","01010",3260,6,9037,"taizi4_dzc_men",2,3);

    static void Verify(string folder,string id,int area,int key,int template,string door,int left,int right)
    {
        using var file=File.OpenRead(Environment.GetEnvironmentVariable("XX_DYNAMIC_ARCHIVE")!);
        using var gzip=new GZipStream(file,CompressionMode.Decompress);
        using var tar=new TarReader(gzip);
        var data=new Dictionary<string,byte[]>();
        while(tar.GetNextEntry() is {} entry)
        {
            var name=Path.GetFileName(entry.Name);
            if(!name.EndsWith(".dnm",StringComparison.Ordinal) && name is not ("sitelist.txt" or "mark.xml" or "height.float" or "recttree.drt")) continue;
            if(!entry.Name.EndsWith($"/{folder}/"+(name=="mark.xml"?"":"area/")+name,StringComparison.Ordinal)) continue;
            using var output=new MemoryStream();
            entry.DataStream!.CopyTo(output);
            data.Add(name,output.ToArray());
        }
        var loaded=new HashSet<string>();
        var navigation=new SceneNavigation(name=>
        {
            Check.True(loaded.Add(name),name);
            return data[name];
        });
        if(area==3260)
        {
            Check.Equal(7,navigation.MeshCount);
            Check.True(data.ContainsKey("02015.dnm") && !loaded.Contains("02015.dnm"));
        }
        var first=navigation.CreateDoors();
        var other=navigation.CreateDoors();
        var original=other.DoorByName(door);
        Check.Equal(id,original.MeshId);
        if(Environment.GetEnvironmentVariable("XX_MAIN_ROOT") is string main && File.Exists(main))
        {
            var catalog=ResourceCatalog.Read(main);
            var resolver=navigation.Resolver;
            var markers=new RefreshMarkers(System.Text.Encoding.UTF8.GetString(data["mark.xml"]));
            var row=AreaRefreshTable.ReadAll(catalog,area,markers,resolver.Resolve,still:true).Entries.Single(e=>e.Key==key);
            Check.True(row.Result.Row!=null,row.Result.Status);
            var selection=FirstNpcDispatch.Plan(area,[row.Result.Row!],[0],[]).Single();
            Check.Equal(template,selection.Template);
            if(area==3260) Check.Equal(0x2210000200000003UL,selection.Marker!.NavigationId);
            var dir=Directory.CreateTempSubdirectory();
            try
            {
                var templateInfo=area==3260 ? new SceneTemplate(451,9,4) : new SceneTemplate(3,1,4);
                var map=dir.CreateSubdirectory(folder);
                var mapArea=map.CreateSubdirectory("area");
                foreach(var (name,bytes) in data)
                    File.WriteAllBytes(Path.Combine(name=="mark.xml"?map.FullName:mapArea.FullName,name),bytes);
                string refresh=$"refresh-still {area} {key}";
                var replies=SceneWorkerTests.RunMap(dir.FullName,main,map.FullName,templateInfo.SceneId,templateInfo.Host,
                    refresh,$"door {door} get",$"door {door} open",refresh,$"door {door} get",$"door {door} close","door missing get");
                Check.Equal($"OK initialized 1 {template} door_state_applied",replies[1]);
                Check.Equal($"OK {id} closed",replies[2]);
                Check.Equal($"OK {id} open",replies[3]);
                Check.Equal($"OK already_initialized 1 {template} door_state_applied",replies[4]);
                Check.Equal($"OK {id} open",replies[5]);
                Check.Equal($"OK {id} closed",replies[6]);
                Check.Equal("ERR door_unresolved",replies[7]);
                using var scene=new SavedScene(dir.FullName,templateInfo,8);
                using var peer=new SavedScene(dir.FullName,templateInfo,9);
                scene.AttachNavigation(navigation);
                peer.AttachNavigation(navigation);
                var spawn=scene.RefreshStill(catalog,markers,area,key);
                Check.True(spawn.Object?.Door is {Applied:true,State:0},spawn.State);
                Check.True(!scene.Door(door).Open);
                Check.True(peer.Door(door).Slots.SequenceEqual(original.Slots));
                Check.True(scene.Door(door,false).Open);
                Check.Equal("already_initialized",scene.RefreshStill(catalog,markers,area,key).State);
                Check.True(scene.Door(door).Open);
                Check.Equal(0,peer.Refresh.QueryStills(area).Length);
                scene.Dispose();
                try { scene.RefreshStill(catalog,markers,area,key); throw new Exception("disposed scene accepted refresh"); }
                catch(ObjectDisposedException) { }
                Check.True(peer.Door(door).Slots.SequenceEqual(original.Slots));
            }
            finally { dir.Delete(true); }
            Check.True(StillDoor.Apply(catalog,template,first).Applied);
        }
        else first.DoorByName(door,true);
        var closed=first.DoorByName(door);
        Check.True(closed.Slots.SequenceEqual([new DoorSlot(left,1,uint.MaxValue),new DoorSlot(right,0,uint.MaxValue)]));
        var opened=first.DoorByName(door,false);
        Check.True(opened.Slots.SequenceEqual([new DoorSlot(left,1,(uint)right),new DoorSlot(right,0,(uint)left)]));
        for(int i=0;i<2;i++)
        {
            var expected=original.FaceNeighbors[i].ToArray();
            Check.True(other.DoorByName(door).FaceNeighbors[i].SequenceEqual(expected));
            expected[1-i]=uint.MaxValue;
            Check.True(closed.FaceNeighbors[i].SequenceEqual(expected));
            expected[1-i]=(uint)(i==0?right:left);
            Check.True(opened.FaceNeighbors[i].SequenceEqual(expected));
        }
    }
}
