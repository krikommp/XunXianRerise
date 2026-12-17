using System.Buffers.Binary;

namespace Server;

// Preserve the opaque fields of each decoded player-save item across moves.
public sealed class InventoryUnit
{
    // starter_inventory.STARTER_ITEM <BBHQ4HB3xI112x
    internal const int Size = 140;
    const int TemplateOffset = 2, IdOffset = 4, PositionOffset = 12, WearOffset = 14,
        MaxWearOffset = 16, QuantityOffset = 18, FlagsOffset = 20, CreatedOffset = 24;
    const byte BoundFlag = 8;
    readonly byte[] bytes;

    public InventoryUnit(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != Size) throw new ArgumentException("ITEM_UNIT_LENGTH", nameof(raw));
        bytes = raw.ToArray();
    }

    public ReadOnlySpan<byte> Raw => bytes;
    public ushort Template => BinaryPrimitives.ReadUInt16LittleEndian(Raw[TemplateOffset..]);
    public ulong Id => BinaryPrimitives.ReadUInt64LittleEndian(Raw[IdOffset..]);
    public ushort Position => BinaryPrimitives.ReadUInt16LittleEndian(Raw[PositionOffset..]);
    public ushort Quantity => BinaryPrimitives.ReadUInt16LittleEndian(Raw[QuantityOffset..]);

    internal ushort Wear => BinaryPrimitives.ReadUInt16LittleEndian(Raw[WearOffset..]);
    internal byte Flags => bytes[FlagsOffset];
    internal bool Bound => (Flags & BoundFlag) != 0;

    // The add packet omits the save marker, id, padding and last four bytes.
    internal ReadOnlySpan<byte> AddHeader => Raw[1..IdOffset];
    internal ReadOnlySpan<byte> AddFields => Raw[PositionOffset..(FlagsOffset + 1)];
    internal ReadOnlySpan<byte> AddData => Raw[CreatedOffset..^4];

    InventoryUnit() => bytes = new byte[Size];

    internal static InventoryUnit Create(ushort template, ulong id, ushort position, ushort durability,
        ushort quantity, bool bound, uint created) =>
        Create(template, id, position, durability, durability, quantity, bound ? BoundFlag : (byte)0, created);

    internal static InventoryUnit Create(ushort template, ulong id, ushort position, ushort wear, ushort maxWear,
        ushort quantity, byte flags, uint created)
    {
        var unit = new InventoryUnit();
        Span<byte> raw = unit.bytes;
        raw[0] = 1;
        BinaryPrimitives.WriteUInt16LittleEndian(raw[TemplateOffset..], template);
        BinaryPrimitives.WriteUInt64LittleEndian(raw[IdOffset..], id);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[PositionOffset..], position);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[WearOffset..], wear);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[MaxWearOffset..], maxWear);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[QuantityOffset..], quantity);
        raw[FlagsOffset] = flags;
        BinaryPrimitives.WriteUInt32LittleEndian(raw[CreatedOffset..], created);
        return unit;
    }

    internal InventoryUnit Bind()
    {
        var copy = new InventoryUnit(bytes);
        copy.bytes[FlagsOffset] |= BoundFlag;
        return copy;
    }

    public InventoryUnit At(ushort position) => WithField(PositionOffset, position);
    public InventoryUnit WithQuantity(ushort quantity) => WithField(QuantityOffset, quantity);

    InventoryUnit WithField(int offset, ushort value)
    {
        var copy = new InventoryUnit(bytes);
        BinaryPrimitives.WriteUInt16LittleEndian(copy.bytes.AsSpan(offset), value);
        return copy;
    }
}
