namespace Server;

public sealed record LootGrant(byte[] Save, byte[][] Packets)
{
    public static LootGrant Prepare(ResourceCatalog catalog, byte[] save, long unixTime, ushort target,
        LootItem[] items, bool quest)
    {
        var inventory=new GiftInventory(catalog,save,unixTime);
        for(int slot=0;slot<items.Length;slot++)
        {
            var item=items[slot];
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
                if(!inventory.Add(item.Template,item.Count,!quest?1:3,3)) throw new InvalidDataException("loot_inventory");
                inventory.Packets.Add(LootPackets.Received(item.Template,item.Count));
            }
            inventory.Packets.Add(LootPackets.Remove(target,slot));
        }
        return new(inventory.Save(save), inventory.Packets.ToArray());
    }
}
