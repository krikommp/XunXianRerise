using System.Buffers.Binary;
using System.Security.Cryptography;
using Server;

namespace XunXian.Persistence;

public sealed record SavedItemRow(
    ulong Id, ushort Template, ushort Position, ushort Wear, ushort MaxWear,
    ushort Quantity, byte Flags, uint CreatedAt, byte[] Raw);

public sealed record CharacterInventory(
    IReadOnlyDictionary<ulong, SavedItemRow> Items,
    IReadOnlyDictionary<int, int> Capacities)
{
    public static readonly CharacterInventory Empty = new(
        new Dictionary<ulong, SavedItemRow>(),
        new Dictionary<int, int>());

    public bool ValueEquals(CharacterInventory? other)
    {
        if (other == null || Items.Count != other.Items.Count || Capacities.Count != other.Capacities.Count) return false;
        foreach (var (id, item) in Items)
            if (!other.Items.TryGetValue(id, out var otherItem) || !InventorySaveCodec.SameItem(item, otherItem)) return false;
        foreach (var (box, capacity) in Capacities)
            if (!other.Capacities.TryGetValue(box, out int otherCapacity) || capacity != otherCapacity) return false;
        return true;
    }
}

public static class InventorySaveCodec
{
    public const int ItemsProperty = 74, CapacitiesProperty = 17, ItemSize = 140;
    public const int TemplateOffset = 2, IdOffset = 4, PositionOffset = 12, WearOffset = 14,
        MaxWearOffset = 16, QuantityOffset = 18, FlagsOffset = 20, CreatedOffset = 24;

    public static SavedItemRow FromRaw(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != ItemSize) throw new InvalidDataException("ITEM_UNIT_LENGTH");
        return new(
            BinaryPrimitives.ReadUInt64LittleEndian(raw[IdOffset..]),
            BinaryPrimitives.ReadUInt16LittleEndian(raw[TemplateOffset..]),
            BinaryPrimitives.ReadUInt16LittleEndian(raw[PositionOffset..]),
            BinaryPrimitives.ReadUInt16LittleEndian(raw[WearOffset..]),
            BinaryPrimitives.ReadUInt16LittleEndian(raw[MaxWearOffset..]),
            BinaryPrimitives.ReadUInt16LittleEndian(raw[QuantityOffset..]),
            raw[FlagsOffset],
            BinaryPrimitives.ReadUInt32LittleEndian(raw[CreatedOffset..]),
            raw.ToArray());
    }

    public static byte[] ProjectRaw(SavedItemRow item)
    {
        if (item.Raw is not { Length: ItemSize }) throw new InvalidDataException("ITEM_UNIT_LENGTH");
        var raw = (byte[])item.Raw.Clone();
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(TemplateOffset), item.Template);
        BinaryPrimitives.WriteUInt64LittleEndian(raw.AsSpan(IdOffset), item.Id);
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(PositionOffset), item.Position);
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(WearOffset), item.Wear);
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(MaxWearOffset), item.MaxWear);
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(QuantityOffset), item.Quantity);
        raw[FlagsOffset] = item.Flags;
        BinaryPrimitives.WriteUInt32LittleEndian(raw.AsSpan(CreatedOffset), item.CreatedAt);
        return raw;
    }

    public static SavedItemRow CloneItem(SavedItemRow item) => item with { Raw = (byte[])item.Raw.Clone() };

    public static bool SameItem(SavedItemRow a, SavedItemRow b) =>
        a.Id == b.Id && a.Template == b.Template && a.Position == b.Position && a.Wear == b.Wear &&
        a.MaxWear == b.MaxWear && a.Quantity == b.Quantity && a.Flags == b.Flags && a.CreatedAt == b.CreatedAt &&
        a.Raw.AsSpan().SequenceEqual(b.Raw);

    public static CharacterInventory Read(SaveDocument document)
    {
        Dictionary<ulong, SavedItemRow> items = [];
        foreach (var group in document.Properties(ItemsProperty))
        {
            if (group[0] == 2)
            {
                items.Clear();
                continue;
            }

            int offset = 3;
            while (group[offset] != 0x11)
            {
                byte operation = group[offset++];
                if (operation == 0x14)
                {
                    items.Remove(BinaryPrimitives.ReadUInt64LittleEndian(group.AsSpan(offset)));
                    offset += sizeof(ulong);
                    continue;
                }

                var item = FromRaw(group.AsSpan(offset, ItemSize));
                items[item.Id] = item;
                offset += ItemSize;
            }
        }
        return new(items, new Dictionary<int, int>(document.Cells(CapacitiesProperty)));
    }

    public static CharacterInventory Read(byte[] blob) => Read(SaveDocument.Parse(blob));
    public static bool HasInventoryProperties(SaveDocument document) => document.HasAnyProperty(ItemsProperty, CapacitiesProperty);
    public static byte[] Strip(SaveDocument document) => document.WithoutProperties(ItemsProperty, CapacitiesProperty);
    public static byte[] Strip(byte[] blob) => Strip(SaveDocument.Parse(blob));

    public static void Validate(CharacterInventory inventory)
    {
        HashSet<ushort> positions = [];
        foreach (var (id, item) in inventory.Items)
        {
            if (id != item.Id) throw new InvalidDataException("ITEM_ID_MISMATCH");
            if (item.Raw is not { Length: ItemSize }) throw new InvalidDataException("ITEM_UNIT_LENGTH");
            if (!positions.Add(item.Position)) throw new InvalidDataException("DUPLICATE_ITEM_POSITION");
        }

        foreach (var (box, capacity) in inventory.Capacities)
            if (box is < 0 or > 255 || capacity is < 0 or > 255) throw new InvalidDataException("BOX_CAPACITY");
    }

    public static byte[] AppendTo(byte[] baseBlob, CharacterInventory inventory)
    {
        if (inventory.Capacities.Count > 0)
            baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Array(CapacitiesProperty, inventory.Capacities, 'B'));
        if (inventory.Items.Count == 0) return baseBlob;

        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x10);
        writer.Write((ushort)ItemsProperty);
        foreach (var item in inventory.Items.Values.OrderBy(item => item.Position).ThenBy(item => item.Id))
        {
            writer.Write((byte)0x13);
            writer.Write(ProjectRaw(item));
        }
        writer.Write((byte)0x11);
        return SaveDelta.Append(baseBlob, stream.ToArray());
    }

    public static void AppendCanonicalDigest(IncrementalHash hash, CharacterInventory inventory)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write(inventory.Capacities.Count);
        foreach (var (box, capacity) in inventory.Capacities.OrderBy(cell => cell.Key))
        {
            writer.Write(box);
            writer.Write(capacity);
        }
        writer.Write(inventory.Items.Count);
        foreach (var item in inventory.Items.Values.OrderBy(item => item.Id))
            writer.Write(ProjectRaw(item));
        hash.AppendData(stream.GetBuffer().AsSpan(0, checked((int)stream.Length)));
    }
}
