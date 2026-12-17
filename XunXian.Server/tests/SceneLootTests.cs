using XunXian.Gateway.Transport;
using XunXian.Protocol;

namespace Server;

static class SceneLootTests
{
    [Test] static void loot_stages_all_rewards_before_commit_and_replays_exact_ids()
    {
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            var root=dir.FullName;
            File.WriteAllText(Path.Combine(root,"index_list.txt"),"hdr\nitems\t41\titems\t0\t1\t0\t0\n");
            var row=new string[43]; row[0]="40"; row[34]="6"; row[42]="2";
            var table=Path.Combine(root,"items.txt");
            File.WriteAllText(table,"hdr\n"+string.Join('\t',row)+"\n");
            File.AppendAllText(Path.Combine(root,"index_list.txt"),"npc\t82\tnpc\t1\t1\t0\t0\npool\t49\tpool\t1\t1\t0\t0\nderive\t56\tderive\t1\t1\t0\t0\nchoice\t57\tchoice\t1\t1\t0\t0\n");
            var npc=new string[20]; npc[1]="1"; npc[15]="100"; npc[16]=npc[17]="20"; npc[18]="0*7";
            File.WriteAllText(Path.Combine(root,"npc.txt"),"hdr\n"+string.Join('\t',npc)+"\n");
            File.WriteAllText(Path.Combine(root,"pool.txt"),"hdr\nP\t7\t2\t2\t1\t39\t500000\n");
            File.WriteAllText(Path.Combine(root,"derive.txt"),"hdr\nD\t39\t8\t40\n");
            File.WriteAllText(Path.Combine(root,"choice.txt"),"hdr\nC\t8\t2*1\n");
            var catalog=ResourceCatalog.Read(root);
            var template=new SceneTemplate(71,9,4);
            var range=new LootRange(2,0,0);
            byte[] saved;
            using(var scene=new SavedScene(root,template,1))
            {
                var seed=SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
                seed=SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,10},{35,5}});
                seed=SavedInventory.Seed(seed,[],new Dictionary<int,int>{{1,2}});
                scene.Import(seed);
                var member=scene.Enter(1,7);
                ushort Drop(int line,int count,ulong owner=1)
                {
                    var id=(ushort)scene.Refresh.InitializeMesh(new(1,line,0),new(1,1,"test",1,0),1,new(line,3),2).Object!.Id;
                    Check.True(scene.Refresh.RegisterLootDeath(id,10,new(5,600),owner,[new(0xff01,20),new(40,count)]));
                    return id;
                }
                LootReceipt Take(ushort id,int slots=20)=>scene.CollectLoot(member,0,11,id,11,100,range,slots,catalog);
                Check.Equal("ERR loot_unavailable",Take(Drop(1,1,2)).Result);
                Check.Equal("ERR loot_inventory",Take(Drop(2,13)).Result);
                var target=Drop(3,8);
                Check.Equal("ERR loot_capacity",Take(target,1).Result);
                Check.True(scene.Snapshot(member).SequenceEqual(seed));
                var receipt=Take(target);
                Check.Equal("OK 1",receipt.Result);
                Check.Equal(7,receipt.Messages.Length);
                Check.True(receipt.Messages is
                [
                    PlayerAttribute { Index: 35, Value: 25 }, LootSlot { Slot: 0, Quantity: 0, Template: 0 },
                    InventoryAdd { Unit.Quantity: 6 }, InventoryAdd { Unit.Quantity: 2 },
                    InventoryReceived { Template: 40, Count: 8, Reason: 3 },
                    LootReceived { Template: 40, Count: 8 }, LootSlot { Slot: 1, Quantity: 0, Template: 0 }
                ]);
                Check.Equal("71FF060401F50300000302C4FA01280000000108000000",
                    Convert.ToHexString(WorldNoticeCodec.Encode(receipt.Messages[5])));
                Check.Equal("718D0300010000000000",Convert.ToHexString(WorldNoticeCodec.Encode(receipt.Messages.Last())));
                saved=scene.Snapshot(member);
                Check.Equal(25,SaveDocument.Parse(saved).Cells(10)[35]);
                var units=SavedInventory.Read(saved).Units.Values.OrderBy(u=>u.Position).ToArray();
                Check.True(units is [{Quantity:6,Bound:true},{Quantity:2,Bound:true}]);
                Check.Equal(0,Take(target).Messages.Length);
                Check.Equal("ERR loot_unavailable",scene.CollectLoot(member,1,12,target,12,101,range,20,catalog).Result);
                Check.Equal(1,scene.Refresh.RemoveDue(16));
                var draws=new Queue<int>([500000,1,500000,1,99]);
                var roll=new DropRoll(new DropTables(catalog),_=>draws.Dequeue());
                var victim=(ushort)scene.Refresh.InitializeMesh(new(1,4,0),new(1,1,"test",1,0),1,new(1,4),2).Object!.Id;
                var loot=scene.Refresh.Defeat(victim,20,new(5,600),1,roll);
                Check.True(loot is [{Template:40,Count:2},{Template:LootItem.Money,Count:20}]);
                Check.True(scene.Refresh.Defeat(victim,20,new(5,600),1,roll)==null && draws.Count==0);
                Check.Equal("ERR loot_capacity",scene.CollectLoot(member,1,12,victim,21,100,range,0,catalog).Result);
                Check.Equal("OK 2",scene.CollectLoot(member,1,12,victim,22,100,range,20,catalog).Result);
                saved=scene.Snapshot(member);
                Check.Equal(45,SaveDocument.Parse(saved).Cells(10)[35]);
                Check.Equal(10,SavedInventory.Read(saved).Units.Values.Sum(u=>u.Quantity));
            }
            File.Delete(table);
            using var reopened=new SavedScene(root,template,1);
            var player=reopened.Enter(1,7);
            var retry=reopened.CollectLoot(player,0,11,3,20,200,range,0,ResourceCatalog.Read(root));
            Check.Equal("OK 1",retry.Result);
            Check.Equal(0,retry.Messages.Length);
            Check.True(saved.SequenceEqual(reopened.Snapshot(player)));
        }
        finally {dir.Delete(true);}
    }
}
