namespace Server;

public sealed record InventoryMove(IReadOnlyDictionary<ulong, InventoryUnit> Units, byte[][] Packets);

public static class InventoryRuntime
{
    public static int StackLimit(IReadOnlyList<string>? row)
    {
        var raw = row?.ElementAtOrDefault(ItemColumns.StackLimit)?.Trim();
        if (raw == "") return 0;
        if (KeyIndex.Decimal(raw ?? "") is not int value || value > ushort.MaxValue)
            throw new InvalidDataException("invalid stack limit");
        return value;
    }

    public const int PositionStride = 200;

    public static bool BagCellExists(ushort position, IReadOnlyDictionary<int, int> capacities)
    {
        int box = position / PositionStride;
        return box is 1 or 4 or 5 && position % PositionStride < capacities.GetValueOrDefault(box);
    }

    // Work on the decoded inventory. A rejected move leaves the input untouched.
    public static InventoryMove? MoveSavedInventory(IReadOnlyDictionary<ulong, InventoryUnit> units,
        IReadOnlyDictionary<int, int> capacities, ushort source, ushort destination, int quantity,
        Func<ushort, int> stackLimit)
    {
        if (source == destination || !BagCellExists(source, capacities) || !BagCellExists(destination, capacities))
            return null;

        InventoryUnit? from = null, to = null;
        foreach (var unit in units.Values)
        {
            if (unit.Position == source)
            {
                if (from != null) return null;
                from = unit;
            }
            else if (unit.Position == destination)
            {
                if (to != null) return null;
                to = unit;
            }
        }
        if (from == null || from.Quantity == 0 || (quantity > 0 && quantity < from.Quantity)) return null;

        var updated = new Dictionary<ulong, InventoryUnit>(units);
        if (to != null && to.Template == from.Template)
        {
            int limit = stackLimit(from.Template);
            if (limit > to.Quantity)
            {
                int transferred = Math.Min(from.Quantity, limit - to.Quantity);
                ushort total = checked((ushort)(to.Quantity + transferred));
                ushort remaining = (ushort)(from.Quantity - transferred);
                updated[to.Id] = to.WithQuantity(total);
                var targetPacket = EncodeQuantity(updated[to.Id]);
                if (remaining == 0)
                {
                    updated.Remove(from.Id);
                    return new(updated, [targetPacket, Packet(1, source)]);
                }
                updated[from.Id] = from.WithQuantity(remaining);
                return new(updated, [targetPacket, EncodeQuantity(updated[from.Id])]);
            }
        }

        // A full matching stack also falls through to a swap.
        updated[from.Id] = from.At(destination);
        if (to != null) updated[to.Id] = to.At(source);
        return new(updated, [EncodeInventoryMove(source, destination)]);
    }

    public static byte[] EncodeInventoryMove(ushort source, ushort destination) => Packet(3, source, destination);

    internal static byte[] EncodeQuantity(InventoryUnit unit) => Packet(2, unit.Position, unit.Quantity);

    static byte[] Packet(byte operation, ushort position, ushort? value = null)
    {
        byte[] header = [0x71, 0xcc, operation, (byte)position, (byte)(position >> 8)];
        return value is ushort v ? [.. header, (byte)v, (byte)(v >> 8)] : header;
    }
}
