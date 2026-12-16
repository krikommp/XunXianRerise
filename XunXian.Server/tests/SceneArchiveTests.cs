using System.Formats.Tar;
using System.IO.Compression;
using System.Security.Cryptography;
namespace Server;

static class SceneArchiveTests
{
    [Test(RequiresEnvironment="XX_DYNAMIC_ARCHIVE")]
    static void restored_navigation_and_hosts()
    {
        const string area="TTYGZS/resource/scn/fb_bangpai01/area/";
        var expected=new Dictionary<string,string>{
            ["sitelist.txt"]="3bb52e29e9693756a08e221da82877fa276d3315dba9e55d1c6ddb914e31569c",
            ["03031.dnm"]="620744a2c9cbf4782ed8c0f11837548bcf6cec054335467532b8e4bc7338c11d",
            ["03030.dnm"]="78a1d548f00c692dae24b398a127550304abc3a4777f487be40ba6723594ff2f",
            ["height.float"]="8480b372099e6ea4cd75ae177a35ded38b3f3a0bb4a23ef29f2166e52e9ef796",
            ["recttree.drt"]="b2f45a3ae68a6926cb5aa6829344395a982747bbe761f25a8b31e6bc0df2295d"};
        var wanted=new HashSet<string>{"cmncfg.txt","gsdbcfg.txt","TTYGZS/debugS/gzs_cfg1.txt","TTYGZS/debugS/gzs_cfg9.txt","TTYGZS/debugS/gzs_cfg_cmn.txt"};
        const string marker="TTYGZS/resource/scn/fb_bangpai01/mark.xml";
        const string map="TTYGZS/resource/scn/fb_menpai";
        foreach(var member in new[]{"mark.xml","area/01010.dnm","area/height.float","area/recttree.drt","area/sitelist.txt"}) wanted.Add(map+"/"+member);
        wanted.Add(marker);
        wanted.UnionWith(expected.Keys.Select(k=>area+k));
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            using var stream=File.OpenRead(Environment.GetEnvironmentVariable("XX_DYNAMIC_ARCHIVE")!);
            using var gzip=new GZipStream(stream,CompressionMode.Decompress);
            using var tar=new TarReader(gzip);
            while(wanted.Count>0 && tar.GetNextEntry() is {} entry)
            {
                var relative=wanted.FirstOrDefault(n=>entry.Name.EndsWith("/shm/"+n,StringComparison.Ordinal));
                if(relative==null) continue;
                wanted.Remove(relative);
                var path=Path.Combine(dir.FullName,relative);
                Directory.CreateDirectory(Path.GetDirectoryName(path)!);
                using var output=File.Create(path);
                entry.DataStream!.CopyTo(output);
            }
            Check.Equal(0,wanted.Count,string.Join(',',wanted));
            byte[] Read(string name)
            {
                var data=File.ReadAllBytes(Path.Combine(dir.FullName,area,name));
                Check.Equal(expected[name],Convert.ToHexStringLower(SHA256.HashData(data)));
                return data;
            }
            var mesh=DnmMesh.Decode(Read("03030.dnm"));
            Check.Equal(947,mesh.Vertices.Count);
            Check.Equal(1115,mesh.Faces.Count);
            var terrain=TerrainHeight.Decode(Read("height.float"));
            var sites=SiteList.Decode(Read("sitelist.txt"));
            Check.True(sites.Sites is [{Id:"03030",Xz:[860,871]},{Id:"03031",Xz:[829,863]}]);
            foreach(var site in sites.Sites) Check.True(terrain.Height(site.Xz![0],site.Xz[1]).HasValue);
            var xml=File.ReadAllBytes(Path.Combine(dir.FullName,marker));
            Check.Equal("a2f914d5450565102b747dd339b58613ce5aa7a258d079877debe855fa864fe8",Convert.ToHexStringLower(SHA256.HashData(xml)));
            var marks=new RefreshMarkers(System.Text.Encoding.UTF8.GetString(xml));
            var portal=marks.Group("menpaichuansong").First(m=>m!=null)!;
            _=Read("03031.dnm");
            var loaded=SceneNavigation.Load(Path.Combine(dir.FullName,area));
            Check.Equal(2,loaded.MeshCount);
            var nav=loaded.Navigation;
            var resolver=loaded.Resolver;
            var hit=resolver.Resolve(portal,false);
            Check.True(hit is {Failure:null,PortalYaw:86,Mesh:true,NavigationId:0x23300000000002C7UL});
            Check.Equal(new NpcFreeCell(914,899),hit!.Portal.Cell);
            Check.True(Math.Abs(hit.MeshHeight!.Value + 58.10963821411133)<1e-5);
            static int Count(NpcFreeRectangle r)=>1+r.Children.Sum(Count);
            Check.Equal(13,Count(RectangleTree.Decode(Read("recttree.drt"))));
            if(Environment.GetEnvironmentVariable("XX_MAIN_ROOT") is string main && File.Exists(main))
            {
                var catalog=ResourceCatalog.Read(main);
                var definitions=new NpcDefinitions(catalog);
                var mapDir=Path.Combine(dir.FullName,map);
                marks=new RefreshMarkers(File.ReadAllText(Path.Combine(mapDir,"mark.xml")));
                loaded=SceneNavigation.Load(Path.Combine(mapDir,"area"));
                nav=loaded.Navigation;
                resolver=loaded.Resolver;
                Check.True(KeyIndex.RegisteredField(main,121,3000,2)!.AsSpan().SequenceEqual("menpailv1"u8));
                OnlineWorldTests.Verify(Path.GetDirectoryName(mapDir)!);
                GameplayRulesTests.VerifyResourcePack(main, Path.GetDirectoryName(mapDir)!, Path.Combine(dir.FullName, "world-pack"), 300);
                var batch=AreaRefreshTable.ReadAll(catalog,3000,marks,resolver.Resolve);
                Check.Equal("ok",batch.Status);
                int?[] keys=[1,2,3,4,5,7,8,9,12,14,16,17,18,21,22,26,33,34,41,42,43,44,45,46,47,48,49,50,51,54,55,56,57,58,59,60,61,62,63,64,65,66,67,68,69,70,71,72,73,74];
                Check.True(batch.Entries.Select(e=>e.Key).SequenceEqual(keys));
                Check.Equal(8,batch.Entries.Count(e=>e.Result.Status=="nonpositive_count"));
                Check.Equal(0,batch.Entries.Count(e=>e.Result.Status=="no_matching_markers"));
                var ready=batch.Entries.Select(e=>e.Result.Row).OfType<NpcRefreshRow>().ToArray();
                Check.Equal(42,ready.Length);
                using var scene=new SavedScene(dir.FullName,new(300,1,4),1);
                using var peer=new SavedScene(dir.FullName,scene.Template,2);
                scene.AttachNavigation(loaded);
                peer.AttachNavigation(loaded);
                var population=scene.Refresh;
                SpawnResult[] Dispatch(SavedScene target)=>target.RefreshNpcs(catalog,marks,3000,
                    new int[ready.Where(r=>r.Candidates.Length>0).Sum(r=>r.Count)],
                    new int[ready.Where(r=>r.RandomMarkers && r.XmlMarkers.Length>0).Sum(r=>r.Count)]).Results;
                string Zeros(int count)=>count==0 ? "-" : string.Join(',',new int[count]);
                var draws=Zeros(ready.Where(r=>r.Candidates.Length>0).Sum(r=>r.Count));
                var points=Zeros(ready.Where(r=>r.RandomMarkers && r.XmlMarkers.Length>0).Sum(r=>r.Count));
                var command=$"refresh-npcs 3000 {draws} {points}";
                var replies=SceneWorkerTests.RunMap(dir.CreateSubdirectory("worker").FullName,main,
                    mapDir,300,1,"refresh-npcs 3000 - -",command,command);
                Check.Equal("ERR malformed",replies[1]);
                Check.Equal("OK 47 0 0 47",replies[2]);
                Check.Equal("OK 0 47 0 47",replies[3]);
                var seeded=SceneWorkerTests.RunMap(dir.CreateSubdirectory("seeded").FullName,main,mapDir,300,1,
                    "refresh-area 2000 42","refresh-area 3000 42","refresh-area 3000 42",
                    "npc-death 1 10 empty","npc-death 1 10 empty","npc-death 2 10 immediate","npc-death 4 10 loot",
                    "npc-tick 10","npc-tick 14.99","npc-tick 15","npc-tick 70","npc-tick 609.99","npc-tick 610","npc-tick 610","npc-tick 609",
                    "npc-death 5 700 loot","npc-drop-cleared 5 706.5","npc-drop-cleared 5 707",
                    "npc-tick 711.499","npc-tick 711.5","npc-tick 1299.99","npc-tick 1300");
                Check.Equal("ERR area_scene_mismatch",seeded[1]);
                Check.Equal("OK 47 4 0 0",seeded[2]);
                Check.Equal("OK 0 0 51 0",seeded[3]);
                Check.True(seeded.Skip(4).SequenceEqual(["OK","ERR npc_unavailable","OK","OK","OK 1 0","OK 0 0",
                    "OK 1 0","OK 0 1","OK 0 0","OK 1 1","OK 0 0","ERR malformed",
                    "OK","OK","ERR drop_unavailable","OK 0 0","OK 1 0","OK 0 0","OK 0 1"]),string.Join(',',seeded));
                var wrong=scene.RefreshNpcs(catalog,marks,2000,[0],[]);
                Check.Equal("area_scene_mismatch",wrong.Batch.Status);
                Check.Equal(0,wrong.Results.Length);
                Check.Equal("area_scene_mismatch",scene.RefreshStill(catalog,marks,2000,1).State);
                Check.Equal(0,scene.Refresh.QueryStills(2000).Length);
                var all=Dispatch(scene);
                Check.Equal(47,all.Length);
                Check.True(all.All(s=>s.State=="initialized"));
                Check.Equal(0,peer.Refresh.Query(3000).Length);
                Check.True(Dispatch(scene).All(s=>s.State=="already_initialized"));
                Check.True(Dispatch(peer).All(s=>s.State=="initialized"));
                Check.Equal(47,peer.Refresh.Query(3000).Length);
                Check.Equal(47,population.Query(3000).Length);
                var stills=AreaRefreshTable.ReadAll(catalog,3000,marks,resolver.Resolve,still:true);
                Check.Equal(4,stills.Entries.Count);
                Check.True(stills.Entries.Select(e=>e.Result.Status).SequenceEqual([
                    "dispatch_inputs","dispatch_inputs","dispatch_inputs","nonpositive_count"]));
                Check.Equal(0,population.QueryStills(3000).Length);
                var rows=stills.Entries.Select(e=>e.Result.Row).OfType<NpcRefreshRow>();
                var plan=FirstNpcDispatch.Plan(3000,rows,new int[4],[]);
                Check.True(plan.Select(p=>p.Template).SequenceEqual([9026,9026,9025,9024]));
                foreach(var selection in plan)
                {
                    var spawn=population.InitializeStill(selection,catalog);
                    Check.True(spawn.Object!=null,spawn.State);
                    Check.Equal("already_initialized",population.InitializeStill(selection,catalog).State);
                }
                Check.True(population.QueryStills(3000).Select(s=>s.Id).SequenceEqual([48,49,50,51]));
                var row=batch.Entries[3].Result.Row;
                Check.True(row is {Count:6,Candidates:[2603]});
                var actual=new SceneRefreshObjects();
                var results=FirstNpcDispatch.Run(actual,definitions,nav,3000,[row!],new int[6],[]);
                Check.True(results.All(s=>s.Object!=null),string.Join(',',results.Select(s=>s.State)));
                Check.True(actual.Query(3000).All(n=>row!.XmlMarkers.Any(m=>m?.NavigationId==n.Placement.NavigationId)));
                Check.True(results.All(s=>s.Object!.Definition.Template==2603));
                var repeat=FirstNpcDispatch.Run(actual,definitions,nav,3000,[row!],new int[6],[]);
                Check.True(repeat.All(s=>s.State=="already_initialized"));
                Check.Equal(6,actual.Query(3000).Length);
                var live=population.Query(3000).Single(n=>n.Source==results[0].Object!.Source);
                var home=live.Placement;
                var lootRoot=dir.CreateSubdirectory("loot").FullName;
                var lootSeed=SaveWriter.EncodePlayerSave(1,7,sceneId:300,gzsIndex:1,
                    positionXyz:[(float)home.Point.X,(float)home.Height,(float)home.Point.Z]);
                lootSeed=SavedPlayerState.UpdateAttributes(lootSeed,new Dictionary<int,int>{{0,6110},{7,10}});
                lootSeed=SavedInventory.Seed(lootSeed,[],new Dictionary<int,int>{{1,4}});
                var take=$"collect 1 1 0 1 {live.Id} 11 100 20";
                var loot=SceneWorkerTests.RunMap(lootRoot,main,mapDir,300,1,"import "+Convert.ToBase64String(lootSeed),"enter 1 7",command,
                    $"npc-loot {live.Id} 10 1 8911*1",$"collect 1 1 0 1 {live.Id} 11 100 0",take,take,"snapshot 1 1");
                Check.Equal("ERR loot_capacity",loot[5],string.Join(',',loot.Take(8)));
                Check.Equal("OK 1 4",loot[6]);
                Check.Equal("OK 1 0",loot[7]);
                Check.Equal((ushort)8911,SavedInventory.Read(SceneWorkerTests.Snapshot(loot[8])).Units.Values.Single().Template);
                var restored=SceneWorkerTests.RunMap(lootRoot,main,mapDir,300,1,"enter 1 7",$"collect 1 2 0 1 {live.Id} 12 101 20","snapshot 1 2");
                Check.Equal("OK 1 0",restored[2]);
                Check.Equal(loot[8],restored[3]);
                var seriesSeed=SavedPlayerState.UpdateAttributes(lootSeed,new Dictionary<int,int>{{1,10},{3,40},{5,30}});
                var run=SceneWorkerTests.RunMap(dir.CreateSubdirectory("series").FullName,main,mapDir,300,1,
                    "import "+Convert.ToBase64String(seriesSeed),"enter 1 7",command,"skill 1 1 0 1 2045 1",
                    $"series-start 1 1 2045 {live.Id} 0",$"series-poll 1 1 0 {live.Id}",
                    $"series-poll 1 1 5 {live.Id}",$"series-poll 1 1 10 {live.Id}");
                Check.Equal("OK",run[5],string.Join(',',run));
                Check.Equal("OK 0 pending",run[6]);
                Check.True(run[7].Split(' ') is ["OK",var hitCount,"pending" or "done"] && int.Parse(hitCount)>0,string.Join(',',run));
                Check.True(run[7].EndsWith(" done") ? run[8]=="ERR no_cast" : run[8].EndsWith(" done"),string.Join(',',run));
                var paidRoot=dir.CreateSubdirectory("paid").FullName;
                var paidSeed=SavedInventory.Update(seriesSeed,[],[InventoryUnit.Create(8006,900,1811,1,1,false,0),InventoryUnit.Create(8911,901,1810,10,1,false,0)]);
                paidSeed=SavedPlayerState.UpdateAttributes(paidSeed,new Dictionary<int,int>{{42,1},{33,2},{9,100}});
                var pay=$"series-cast 1 1 1 2 2045 {live.Id} 1";
                var paid=SceneWorkerTests.RunMap(paidRoot,main,mapDir,300,1,"import "+Convert.ToBase64String(paidSeed),"enter 1 7",command,"skill 1 1 0 1 2045 1",pay,pay,$"series-cast 1 1 2 3 2045 {live.Id} 2","snapshot 1 1",
                    $"series-poll 1 1 2 {live.Id}","npc-tick 6","npc-tick 11",$"series-poll 1 1 11 {live.Id}");
                Check.Equal("ERR automatic_cast",paid[9]);
                Check.True(paid[10].Contains("hits="),paid[10]);
                Check.Equal("ERR no_cast",paid[12]);
                Check.Equal("OK 2",paid[5],string.Join(',',paid.Take(8)));
                Check.Equal(paid[5],paid[6]);
                Check.Equal("ERR cooldown",paid[7]);
                var cost=Series.Load(catalog).Skills[2045].Cost;
                Check.True(cost>0);
                Check.Equal(100-cost,SaveDocument.Parse(SceneWorkerTests.Snapshot(paid[8])).Cells(10)[9]);
                var poor=SavedPlayerState.UpdateAttributes(paidSeed,new Dictionary<int,int>{{9,cost-1}});
                var denied=SceneWorkerTests.RunMap(dir.CreateSubdirectory("insufficient").FullName,main,mapDir,300,1,
                    "import "+Convert.ToBase64String(poor),"enter 1 7",command,"skill 1 1 0 1 2045 1","snapshot 1 1",pay,"snapshot 1 1");
                Check.Equal("ERR insufficient_resource",denied[6]);
                Check.Equal(denied[5],denied[7]);
                var replay=SceneWorkerTests.RunMap(paidRoot,main,mapDir,300,1,"enter 1 7",$"series-cast 1 2 1 2 2045 {live.Id} 1","snapshot 1 2");
                Check.Equal("OK 2",replay[2]);
                Check.Equal(paid[8],replay[3]);
                var lifetime=WorldDefines.Lifetime(catalog);
                Check.Equal(new NpcLifetime(5,600),lifetime);
                Check.True(peer.Refresh.RegisterDeath(live.Id,10,NpcRemains.Loot,lifetime));
                Check.Equal(0,peer.TickNpcs(609.99).Removed);
                var simultaneous=peer.TickNpcs(610);
                Check.Equal(1,simultaneous.Removed);
                Check.Equal(home,simultaneous.Spawned.Single().Placement);
                scene.Import(SaveWriter.EncodePlayerSave(1,7,sceneId:300,gzsIndex:1,
                    positionXyz:[(float)home.Point.X,(float)home.Height,(float)home.Point.Z]));
                var occupant=scene.Enter(1,7);
                Check.True(population.ScheduleRespawn(live.Id,10) && population.RemoveNpc(live.Id));
                var moved=scene.RespawnDue(610).Single();
                Check.True(moved.Placement.Point!=home.Point);
                Check.Equal(moved.Placement,resolver.GroundSegment(home,moved.Placement.Point));
                scene.Leave(occupant);
                Check.True(population.ScheduleRespawn(moved.Id,620) && population.RemoveNpc(moved.Id));
                Check.Equal(home,scene.RespawnDue(1220).Single().Placement);
                var original=results[0].Object!;
                Check.Equal(600,original.RespawnSeconds);
                Check.True(actual.ScheduleRespawn(original.Id,10));
                Check.True(actual.RemoveNpc(original.Id));
                Check.Equal(0,actual.RespawnDue(609.99,[],(_,_)=>null).Length);
                var revived=actual.RespawnDue(610,[],(_,_)=>null).Single();
                Check.Equal(original.Placement,revived.Placement);
                Check.Equal(1,revived.Generation);
                Check.Equal(6,actual.Query(3000).Length);
                var report=Preload71.Inspect(main,dir.FullName);
                Check.Equal("skipped_host_type",report.Configurations[0].Route);
                Check.Equal("eligible_for_construction",report.Configurations[1].Route);
                Check.Equal("unknown",report.InstanceCreated);
            }
        }
        finally {dir.Delete(true);}
    }
}
