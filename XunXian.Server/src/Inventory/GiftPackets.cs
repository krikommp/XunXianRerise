namespace Server;

internal static class GiftPackets
{
    public static byte[] Add(InventoryUnit unit) =>
        [0x71, 0xcc, 0, .. unit.AddHeader, .. unit.AddFields, .. unit.AddData];

    public static byte[] Quantity(InventoryUnit unit) => InventoryRuntime.EncodeQuantity(unit);

    public static byte[] Notice(ushort template, ushort count, byte notice) =>
        [0x71, 0xcc, 4, (byte)template, (byte)(template >> 8), (byte)count, (byte)(count >> 8), notice];
}
