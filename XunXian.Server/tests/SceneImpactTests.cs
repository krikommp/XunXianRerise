namespace Server;

static class SceneImpactTests
{
    [Test] static void direct_hits_award_first_attacker_before_range_gate()
    {
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            void Put(string name,string body)=>File.WriteAllText(Path.Combine(dir.FullName,name+".txt"),"hdr\n"+body+"\n");
            Put("index_list","npc\t82\tnpc\t1\t1\t0\t0\npic\t83\tpic\t1\t1\t0\t0\nfight\t88\tfight\t0\t1\t0\t0\ndef\t23\tdef\t0\t1\t0\t0");
            File.AppendAllText(Path.Combine(dir.FullName,"index_list.txt"),"level\t33\tlevel\t0\t1\t0\t0\n");
            Put("level","1\t0\t0\t0\t0\t0\t0\t0\t11\t3");
            var npc=new string[20]; npc[0]="test"; npc[1]="1"; npc[4]="2"; npc[5]="3"; npc[15]="100"; npc[16]=npc[17]="7";
            Put("npc",string.Join('\t',npc));
            Put("pic","model\t3"+new string('\t',23)+"0");
            var fight=Enumerable.Repeat("0",25).ToArray(); fight[0]="2"; fight[14]="3"; fight[24]="100";
            Put("fight",string.Join('\t',fight));
            Put("def","57\t5\n73\t600\n74\t5\n123\t2");
            var catalog=ResourceCatalog.Read(dir.FullName);
            var roll=new DropRoll(new(catalog),_=>0);
            using var scene=new SavedScene(dir.FullName,new(71,9,8),1);
            SceneMember Enter(ulong id)
            {
                var seed=SaveWriter.EncodePlayerSave(id,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
                scene.Import(SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{0,1},{1,1},{3,39},{5,100},{7,10}}));
                return scene.Enter(id,7);
            }
            var a=Enter(1); var b=Enter(2); var c=Enter(3);
            ushort Spawn(int x)=>(ushort)scene.Refresh.InitializeMesh(new(1,x,0),new(1,3,"test",1,0),1,new(x,3),2).Object!.Id;
            ImpactResult Hit(SceneMember source,ushort target,int damage)=>scene.DirectImpact(source,target,damage,10,catalog,roll);
            var id=Spawn(1);
            Check.Equal(99,Hit(a,id,1).Health);
            Check.Equal(1UL,Hit(b,id,100).Recipient);
            Check.Equal("ERR loot_unavailable",scene.CollectLoot(b,0,1,id,11,100,null,10,catalog).Result);
            Check.Equal("OK 1",scene.CollectLoot(a,0,1,id,11,100,null,10,catalog).Result);
            Check.Equal(7,SaveDocument.Parse(scene.Snapshot(a)).Cells(10)[35]);
            var rules=new SceneRules(dir.FullName);
            var mixed=Spawn(0);
            Check.Equal(82,scene.StrikeImpact(a,mixed,new(false,13,85,100),11,rules,roll).Health);
            Check.Equal(1UL,scene.StrikeImpact(b,mixed,new(true,72,100,100),11,rules,roll).Recipient);
            Check.Equal("OK 2",scene.CollectLoot(a,1,3,mixed,12,101,null,10,catalog).Result);
            Check.Equal(14,SaveDocument.Parse(scene.Snapshot(a)).Cells(10)[35]);
            var far=Spawn(2);
            Hit(a,far,1);
            Check.True(scene.Move(a,2,2,7,2,3).StartsWith("OK "));
            Check.True(Hit(b,far,99).Recipient==null);
            var fallback=Spawn(3);
            Hit(a,fallback,1); Hit(b,fallback,10); scene.Leave(a);
            Check.Equal(2UL,Hit(c,fallback,100).Recipient);

            var series=new SeriesTests.Fixture().Compile();
            Check.Equal("OK 1",scene.GrantSkill(c,0,1,2045,1));
            var primary=Spawn(4);
            var extra=Spawn(-1);
            var locked=scene.Refresh.LiveNpc(primary)!;
            var cast=new SeriesCast(series,2045,locked,0);
            ImpactResult[] Poll(double now)=>cast.Settle(scene,c,now,new HashSet<ushort>{extra,primary},rules,roll,()=>100);
            Check.Equal(0,Poll(.11).Length);
            Check.True(Poll(.12).Select(h=>h.Health).SequenceEqual([82,82]));
            Check.Equal(0,Poll(.32).Length);
            Check.Equal(0,Poll(.67).Length);
            Check.Equal(1,Poll(.681).Length);
            Check.Equal(0,Poll(.69).Length);
            Hit(c,primary,100);
            Check.Equal(0,Poll(.74).Length);
            Check.True(cast.Complete);
            var lethal=Spawn(2+10);
            // Use a fresh primary inside the caster's radius, with an existing secondary.
            var close=Spawn(-2);
            Hit(b,close,90);
            var burst=new SeriesCast(series,2045,scene.Refresh.LiveNpc(close)!,0);
            var group=burst.Settle(scene,c,.12,new HashSet<ushort>{close,extra,lethal},rules,roll,()=>100);
            Check.Equal(2,group.Length);
            Check.Equal(0,group[0].Health);
            Check.Equal(64,group[1].Health);
            var stale=new SeriesCast(series,2045,locked,0);
            Check.Equal(0,stale.Poll(1,(1,2,3),new Dictionary<int,SceneNpc>{{primary,locked with {Generation=1}}},_=>0).Length);
        }
        finally {dir.Delete(true);}
    }
}
