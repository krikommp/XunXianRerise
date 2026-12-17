using XunXian.Protocol;
using System.Globalization;

namespace Server;

public static class EquipmentRuntime
{
    public const int EquipBox = 9, ItemTable = TableIds.Item;
    static readonly (int Attribute, int Column)[] FlatFields =
        [(0, 22), (1, 21), (2, 24), (3, 23), (14, 19), (15, 20)];

    internal static bool Equipped(InventoryUnit unit) => unit.Position / InventoryRuntime.PositionStride == EquipBox;
    internal static bool HasWear(InventoryUnit unit) => unit.Wear != 0;
    static int Number(string value) => int.Parse(value.Trim(), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
    internal static int Optional(string value) => string.IsNullOrWhiteSpace(value) ? 0 : Number(value);
    internal static int?[] Values(string value) => string.IsNullOrWhiteSpace(value) ? [] :
        value.Split('*').Select(s => s.Length == 0 ? (int?)null : Number(s)).ToArray();

    static ushort Slot(IReadOnlyList<string> cells) => Number(cells[2]) switch
    {
        100 => 1810, 101 => 1811, 102 => 1812, 203 => 1803, 300 => 1815, 303 => 1816,
        305 => 1817, 306 => 1818, 307 => 1819, 200 => 1800, 201 => 1801,
        204 => 1804, 205 => 1805, 206 => 1806, 207 => 1807, _ => 0
    };

    internal static bool CanEquipFromBag(IReadOnlyList<string> cells) =>
        cells.Count > 30 && Slot(cells) != 0 && Optional(cells[30]) == 0;

    internal static bool Eligible(IReadOnlyList<string> cells, IReadOnlyDictionary<int, int> attributes)
    {
        bool Allows(int column, int index) => string.IsNullOrWhiteSpace(cells[column]) ||
            (attributes.TryGetValue(index, out int value) && Values(cells[column]).Contains(value));
        return Allows(9, 33) && Allows(10, 42) && string.IsNullOrWhiteSpace(cells[33]) &&
            attributes.GetValueOrDefault(1) >= Optional(cells[11]) &&
            (string.IsNullOrWhiteSpace(cells[13]) ||
             (attributes.TryGetValue(32, out int sex) && sex == Number(cells[13])));
    }

    static bool SingleItem(InventoryUnit unit) => unit.Quantity == 1 && (unit.Flags & 0xf0) == 0;

    // row(tableId, key) returns the full zero-based cell list, or null for a missing row.
    public static SavedInventoryMove? MoveSavedEquipment(Func<int, int, IReadOnlyList<string>?> row,
        byte[] save, ushort source, ushort destination)
    {
        var (units, capacities) = SavedInventory.Read(save);
        var attributes = SaveDocument.Parse(save).Cells(10);
        if (attributes.GetValueOrDefault(7, 1) <= 0) return null;
        bool EquipmentCell(ushort position) => position / InventoryRuntime.PositionStride == EquipBox &&
            position % InventoryRuntime.PositionStride < capacities.GetValueOrDefault(EquipBox);
        InventoryUnit? At(ushort position) => units.Values.SingleOrDefault(u => u.Position == position);
        IReadOnlyList<string> Item(InventoryUnit u) => row(ItemTable, u.Template) ??
            throw new KeyNotFoundException($"Missing item {u.Template}");

        bool fromEquipment = EquipmentCell(source);
        if (!fromEquipment && !InventoryRuntime.BagCellExists(source, capacities)) return null;
        var from = At(source);
        if (from == null) return null;
        var cells = Item(from);
        ushort slot = Slot(cells);
        if (slot == 0 || !SingleItem(from)) return null;
        if (fromEquipment)
        {
            if (source != slot || !InventoryRuntime.BagCellExists(destination, capacities)) return null;
        }
        else
        {
            if (destination == EquipBox) destination = slot;
            if (destination != slot || !EquipmentCell(destination) || !Eligible(cells, attributes)) return null;
        }

        var target = At(destination);
        if (target != null)
        {
            var other = Item(target);
            bool canSwap = Slot(other) == slot && SingleItem(target);
            if (fromEquipment && !canSwap)
            {
                int box = destination / InventoryRuntime.PositionStride;
                int first = box * InventoryRuntime.PositionStride;
                int count = Math.Min(capacities[box], InventoryRuntime.PositionStride);
                var occupied = units.Values.Select(unit => (int)unit.Position).ToHashSet();
                int free = Enumerable.Range(first, count).FirstOrDefault(position => !occupied.Contains(position));
                if (free == 0) return null;
                destination = (ushort)free;
                target = null;
            }
            else if (!canSwap) return null;
            else if (fromEquipment)
            {
                if (!Eligible(other, attributes)) return null;
                cells = other;
            }
        }

        List<InventoryUnit> updates = [from.At(destination)];
        if (target != null) updates.Add(target.At(source));
        List<ServerMessage> messages = [new InventoryRelocate(source, destination)];
        // Bind only the incoming item, including a reverse swap from the equipment box.
        int incoming = fromEquipment ? 1 : 0;
        if (incoming < updates.Count && !updates[incoming].Bound && Optional(cells[ItemColumns.Binding]) == 1)
        {
            updates[incoming] = updates[incoming].Bind();
            messages.Add(new InventoryBound(slot));
        }
        return new(SavedInventory.Update(save, updates), messages.ToArray(), destination);
    }

    public static Dictionary<int, int> FlatEquipmentAttributes(Func<int, int, IReadOnlyList<string>?> row, byte[] save)
    {
        var result = FlatFields.ToDictionary(field => field.Attribute, _ => 0);
        foreach (var unit in SavedInventory.Read(save).Units.Values)
        {
            if (!Equipped(unit) || !HasWear(unit)) continue;
            var cells = row(ItemTable, unit.Template);
            if (cells == null || unit.Position > 1810) continue;
            if (cells.Count <= 2) throw new InvalidDataException("missing item category");
            if (Slot(cells) != unit.Position) continue;
            if (cells.Count <= 24) throw new InvalidDataException("missing equipment attributes");
            foreach (var (attribute, column) in FlatFields) result[attribute] += Optional(cells[column]);
        }
        return result;
    }
}
