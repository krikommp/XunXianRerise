using System.Runtime.CompilerServices;

namespace Server;

internal sealed record GiftItemFormat(ushort Template, int Limit, ushort Durability, bool Bound, bool Timed)
{
    static readonly ConditionalWeakTable<ResourceCatalog, ILookup<int, ScheduleRow>> Items = new();

    public static GiftItemFormat? Read(ResourceCatalog catalog, int template)
    {
        var rows = Items.GetValue(catalog, static source =>
            source.ReadScheduleRows(EquipmentRuntime.ItemTable, 0, 1).ToLookup(row => row.EventId));
        var cells = rows[template].SingleOrDefault()?.Cells;
        if (cells == null || cells.Count <= ItemColumns.Binding || !string.IsNullOrWhiteSpace(cells[41])) return null;

        int? Number(int column, int fallback = 0)
        {
            string text = cells[column].Trim();
            return text.Length == 0 ? fallback : KeyIndex.Decimal(text);
        }

        if (Number(ItemColumns.StackLimit, 1) is not int limit || limit is < 1 or > ushort.MaxValue ||
            Number(18) is not int wear || wear is < 0 or > ushort.MaxValue ||
            Number(ItemColumns.Binding) is not int binding || Number(40) is null or < 0) return null;
        bool timed = !string.IsNullOrWhiteSpace(cells[39]) || !string.IsNullOrWhiteSpace(cells[40]);
        return new((ushort)template, limit, (ushort)wear, binding == 2, timed);
    }

    public InventoryUnit Create(ulong id, ushort position, ushort count, uint created) =>
        InventoryUnit.Create(Template, id, position, Durability, count, Bound, created);
}
