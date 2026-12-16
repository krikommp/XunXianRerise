using XunXian.Protocol;
using System.Buffers.Binary;

namespace Server;

public sealed record SavedInventoryMove(byte[] Blob, ServerMessage[] Messages, ushort Destination);

public static class SavedInventory
{
    const int Items = 74, ByteFlags = 17;

    public static (IReadOnlyDictionary<ulong, InventoryUnit> Units, IReadOnlyDictionary<int, int> Capacities)
        Read(byte[] blob)
    {
        var document = SaveDocument.Parse(blob);
        var units = new Dictionary<ulong, InventoryUnit>();
        // SaveDocument validates operation widths. Replay every delta in stream order.
        foreach (var group in document.Properties(Items))
        {
            if (group[0] == 2)
            {
                units.Clear();
                continue;
            }
            int offset = 3;
            while (group[offset] != 0x11)
            {
                byte operation = group[offset++];
                if (operation == 0x14)
                {
                    units.Remove(BinaryPrimitives.ReadUInt64LittleEndian(group.AsSpan(offset)));
                    offset += sizeof(ulong);
                }
                else
                {
                    var unit = new InventoryUnit(group.AsSpan(offset, InventoryUnit.Size));
                    units[unit.Id] = unit;
                    offset += InventoryUnit.Size;
                }
            }
        }
        return (units, document.Cells(ByteFlags));
    }

    public static byte[] Update(byte[] blob, IEnumerable<InventoryUnit> updates,
        IEnumerable<InventoryUnit>? added = null, IEnumerable<ulong>? removed = null)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x10);
        writer.Write((ushort)Items);
        foreach (var unit in updates)
        {
            writer.Write((byte)0x12);
            writer.Write(unit.Raw);
        }
        foreach (var unit in added ?? [])
        {
            writer.Write((byte)0x13);
            writer.Write(unit.Raw);
        }
        foreach (ulong id in removed ?? [])
        {
            writer.Write((byte)0x14);
            writer.Write(id);
        }
        writer.Write((byte)0x11);
        return SaveDelta.Append(blob, stream.ToArray());
    }

    public static byte[] Seed(byte[] blob, IEnumerable<InventoryUnit> units, IReadOnlyDictionary<int, int> boxCapacities)
    {
        if (Read(blob).Units.Count != 0) throw new InvalidDataException("FIRST_LOGIN_INVENTORY_ALREADY_PRESENT");
        foreach (var (box, cells) in boxCapacities)
            if (box is < 1 or > 10 || cells is < 0 or > InventoryRuntime.PositionStride)
                throw new InvalidDataException("INITIAL_BOX_CAPACITY");
        var flags = SaveWriter.Array(ByteFlags, boxCapacities, 'B');
        return Update(SaveDelta.Append(blob, flags), [], units);
    }

    public static SavedInventoryMove? Move(byte[] blob, ushort source, ushort destination, int quantity,
        Func<ushort, int> stackLimit)
    {
        if (source == destination) return null;
        var (units, capacities) = Read(blob);
        var move = InventoryRuntime.MoveSavedInventory(units, capacities, source, destination, quantity, stackLimit);
        if (move == null) return null;

        // Python emits the destination first for both swaps and stack transfers.
        var updates = move.Units.Values.Where(unit => unit.Position == destination || unit.Position == source)
            .OrderByDescending(unit => unit.Position == destination);
        var removed = units.Keys.Where(id => !move.Units.ContainsKey(id));
        return new(Update(blob, updates, removed: removed), move.Messages, destination);
    }
}
