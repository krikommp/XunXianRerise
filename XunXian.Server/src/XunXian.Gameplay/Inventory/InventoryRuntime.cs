using XunXian.Protocol;

namespace Server;

public sealed record InventoryMove(IReadOnlyDictionary<ulong, InventoryUnit> Units, ServerMessage[] Messages);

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
                var targetChange = new InventoryQuantity(destination, total);
                if (remaining == 0)
                {
                    updated.Remove(from.Id);
                    return new(updated, [targetChange, new InventoryRemove(source)]);
                }
                updated[from.Id] = from.WithQuantity(remaining);
                return new(updated, [targetChange, new InventoryQuantity(source, remaining)]);
            }
        }

        // A full matching stack also falls through to a swap.
        updated[from.Id] = from.At(destination);
        if (to != null) updated[to.Id] = to.At(source);
        return new(updated, [new InventoryRelocate(source, destination)]);
    }
}
