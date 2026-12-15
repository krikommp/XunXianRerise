namespace Server;

public readonly record struct LootItem(int Template,int Count)
{
    public const int Money=0xff01;
}
public sealed record LootReceipt(string Result,byte[][] Packets);
public sealed record LootRange(float Reach,float PlayerRadius,float TargetRadius);

public sealed partial class SceneRefreshObjects
{
    internal sealed record Drop(ulong Owner,LootItem[] Items,int? Quest);
    private readonly Dictionary<int,Drop> drops=[];

    internal LootItem[]? Defeat(ushort target, double now, NpcLifetime lifetime, ulong owner, DropRoll roll)
    {
        if (!present.TryGetValue(target,out var npc) || removals.ContainsKey(target) || dead.Contains(target)) return null;
        var items=roll.Roll(npc.Definition.Template);
        bool registered=items.Length==0 ? RegisterDeath(target,now,NpcRemains.Empty,lifetime)
            : RegisterLootDeath(target,now,lifetime,owner,items);
        return registered ? items : null;
    }

    public bool RegisterLootDeath(ushort target,double now,NpcLifetime lifetime,ulong owner,
        IEnumerable<LootItem> items,int? quest=null)
    {
        var batch=items.ToArray();
        if(batch.Length is 0 or >256 || batch.Any(i=>i.Count<=0) ||
            quest!=null && (batch.Length!=1 || batch[0].Count!=1)) return false;
        if(!RegisterDeath(target,now,NpcRemains.Loot,lifetime)) return false;
        drops.Add(target,new(owner,batch,quest));
        return true;
    }

    internal Drop? OpenLoot(ushort target,ulong owner,double now,NpcFreePosition position,LootRange? configured,byte[] save,ResourceCatalog catalog)
    {
        if(!drops.TryGetValue(target,out var drop) || drop.Owner!=owner || !double.IsFinite(now) ||
            !removals.TryGetValue(target,out var corpse) || now<corpse.Death || now>=corpse.Deadline ||
            !present.TryGetValue(target,out var npc) || SaveDocument.Parse(save).Cells(10).GetValueOrDefault(7)<=0) return null;
        var range=configured ?? new NpcDefinitions(catalog).LootRange(save,npc.Definition.Template);
        var p=npc.Placement.Point;
        float distance=(float)double.Hypot(position.X-p.X,position.Z-p.Z);
        if(!(distance-range.PlayerRadius-range.TargetRadius<=range.Reach)) return null;
        if(drop.Quest is int quest && (SavedQuests.ReadStatus(save,quest)!=2 || SavedInventory.Read(save).Units.Values.Any(
            u=>u.Template==drop.Items[0].Template && u.Position/InventoryRuntime.PositionStride==3))) return null;
        return drop;
    }

    public void ReleaseLoot(ulong owner,double now)
    {
        foreach(var pair in drops.Where(p=>p.Value.Owner==owner).ToArray()) ClearDrop(pair.Key,now);
    }
}

public sealed partial class World
{
    internal (double X,double Y,double Z) ScenePosition(SceneMember member)
    {
        var xyz=Member(member.Id,member.Generation).Exact ?? throw Error("world:MissingPosition3");
        return (xyz[0],xyz[1],xyz[2]);
    }

    internal NpcFreePosition LootPosition(SceneMember member)
    {
        var point=ScenePosition(member);
        return new(point.X,point.Z);
    }
}

public sealed partial class SavedScene
{
    public LootReceipt CollectLoot(SceneMember member,ulong revision,ulong operation,ushort target,
        double now,long unixTime,LootRange? range,int availablePackets,ResourceCatalog catalog)
    {
        Check(member);
        byte[][] packets=[];
        byte[] Prepare(byte[] save)
        {
            var drop=Refresh.OpenLoot(target,member.Id,now,world.LootPosition(member),range,save,catalog)
                ?? throw new InvalidDataException("loot_unavailable");
            var inventory=new GiftInventory(catalog,save,unixTime);
            for(int slot=0;slot<drop.Items.Length;slot++)
            {
                var item=drop.Items[slot];
                if(item.Template==LootItem.Money)
                {
                    int balance=SaveDocument.Parse(save).Cells(10).GetValueOrDefault(35);
                    if(balance>int.MaxValue-item.Count) throw new InvalidDataException("money_overflow");
                    balance+=item.Count;
                    save=SavedPlayerState.UpdateAttributes(save,new Dictionary<int,int>{{35,balance}});
                    inventory.Packets.Add(RecoveryPackets.Attribute(35,balance));
                }
                else
                {
                    if(!inventory.Add(item.Template,item.Count,drop.Quest==null?1:3,3)) throw new InvalidDataException("loot_inventory");
                    inventory.Packets.Add(LootPackets.Received(item.Template,item.Count));
                }
                inventory.Packets.Add(LootPackets.Remove(target,slot));
            }
            if(inventory.Packets.Count>availablePackets) throw new InvalidDataException("loot_capacity");
            packets=inventory.Packets.ToArray();
            return inventory.Save(save);
        }
        string result=world.EditSave(member.Id,member.Generation,revision,operation,$"loot {target}",appendDelta:Prepare);
        if(!result.StartsWith("OK ",StringComparison.Ordinal) || packets.Length==0) return new(result,[]);
        Refresh.ClearDrop(target,now);
        return new(result,packets);
    }
}
