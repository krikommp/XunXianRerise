namespace Server;

static class NpcDefinitionsTests
{
    [Test] static void registered_npc_refresh_uses_effective_level()
    {
        var tmp = Directory.CreateTempSubdirectory();
        try
        {
            var root = Environment.GetEnvironmentVariable("XX_NPC_TEST_ROOT") ?? tmp.FullName;
            if (root == tmp.FullName)
            {
                File.WriteAllText(Path.Combine(root,"index_list.txt"),"hdr\na\t82\ta\t1\t0\t0\t1\nb\t83\tb\t1\t0\t0\t1\nc\t88\tc\t0\t0\t0\t1\n");
                File.WriteAllText(Path.Combine(root,"a.txt"),"陈大善人\t6110\t12\t21\t1\t3585");
                File.WriteAllText(Path.Combine(root,"b.txt"),"model\t3585");
                File.WriteAllText(Path.Combine(root,"c.txt"),"1\t1" + new string('\t',24) + "110");
            }
            var defs = new NpcDefinitions(ResourceCatalog.Read(root));
            const ulong id = (1UL << 61) | (1UL << 54);
            var nav = new NpcFreeNavigation(new(id,0,0,8,1,[]),3,(x,z)=>1);
            var objects = new SceneRefreshObjects();
            var markers = new RefreshMarkers("<Root><Mark><Nodes><value><Alias>a</Alias><Pos>{2,0,2}</Pos><Yaw>-190</Yaw></value><value><Alias>a</Alias><Pos>{4,0,4}</Pos><Yaw>90</Yaw></value></Nodes></Mark></Root>");
            var parsed = NpcRowParser.Parse(1,["","","6110","","","","2","a"],markers,
                new RectangleMarkerResolver(nav).Resolve);
            Check.Equal("dispatch_inputs",parsed.Status);
            var row = parsed.Row!;
            bool failed = false;
            try { FirstNpcDispatch.Run(objects,defs,nav,1,[row],[0],[]); }
            catch (ArgumentException) { failed = true; }
            Check.True(failed);
            Check.Equal(0,objects.Query(1).Length);
            var batch = FirstNpcDispatch.Run(objects,defs,nav,1,[row],[0,0],[]);
            var result = batch[0];
            Check.Equal(1,result.Object!.Id);
            Check.Equal(350,result.Object.PortalYaw);
            Check.Equal(270,batch[1].Object!.PortalYaw);
            Check.Equal(id,result.Object.Placement.NavigationId);
            Check.Equal(new NpcFreePosition(2,2),result.Object.Placement.Point);
            Check.Equal(new NpcFreePosition(4,4),batch[1].Object!.Placement.Point);
            Check.True(FirstNpcDispatch.Run(objects,defs,nav,1,[row],[0,0],[]).All(r => r.State == "already_initialized"));
            Check.Equal(2,objects.Query(1).Length);
            Check.Equal("initialized",result.State);
            Check.Equal(new NpcDefinition(6110,3585,"陈大善人",1,100),result.Object!.Definition);
        }
        finally { tmp.Delete(true); }
    }

    [Test] static void duplicate_optional_and_required_npc_rows()
    {
        var tmp = Directory.CreateTempSubdirectory();
        try
        {
            void Put(string name,string data) => File.WriteAllText(Path.Combine(tmp.FullName,name+".txt"),data);
            Put("index_list","hdr\na\t82\ta\t1\t0\t0\t1\nb\t83\tb\t1\t0\t0\t1\nc\t88\tc\t0\t0\t0\t1\n");
            Put("a","npc\t1\t12\t0\t9\t4");
            Put("b","model\t4");
            Put("c","9\t8\n9\t7");
            NpcDefinition? Load() => new NpcDefinitions(ResourceCatalog.Read(tmp.FullName)).Resolve(1);
            Check.Equal(new NpcDefinition(1,4,"npc",12,null),Load());
            Put("b","model\t4\nmodel\t4");
            Check.True(Load() == null);
            Put("b","model\t5");
            Check.True(Load() == null);
        }
        finally { tmp.Delete(true); }
    }
}
