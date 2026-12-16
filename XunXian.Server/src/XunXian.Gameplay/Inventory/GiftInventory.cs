using XunXian.Protocol;
using System.Security.Cryptography;

namespace Server;

public sealed class GiftInventory
{
    readonly ResourceCatalog catalog;
    readonly long now;
    readonly IReadOnlyDictionary<ulong, InventoryUnit> original;
    readonly IReadOnlyDictionary<int, int> capacities;
    IReadOnlyDictionary<ulong, InventoryUnit> units;

    public List<ServerMessage> Messages { get; } = [];

    public GiftInventory(ResourceCatalog catalog, byte[] save, long now)
    {
        this.catalog = catalog;
        this.now = now;
        (original, capacities) = SavedInventory.Read(save);
        units = original;
    }

    public bool Add(int template, int count, int box, int notice)
    {
        if (box is not (1 or 3) || template is < 0 or > ushort.MaxValue ||
            count is < 1 or > ushort.MaxValue || notice is < 0 or > byte.MaxValue) return false;
        var item = GiftItemFormat.Read(catalog, template);
        if (item == null) return false;

        // Publish the changes only if the whole grant fits.
        var staged = new Dictionary<ulong, InventoryUnit>(units);
        List<ServerMessage> messages = [];
        int remaining = count;
        const int stride = InventoryRuntime.PositionStride;
        foreach (var unit in units.Values.Where(u => u.Template == template && u.Position / stride == box)
                     .OrderBy(u => u.Position))
        {
            int amount = Math.Min(remaining, item.Limit - unit.Quantity);
            if (amount <= 0) continue;
            var updated = unit.WithQuantity((ushort)(unit.Quantity + amount));
            staged[unit.Id] = updated;
            messages.Add(new InventoryQuantity(updated.Position, updated.Quantity));
            remaining -= amount;
            if (remaining == 0) break;
        }

        if (remaining > 0)
        {
            if (item.Timed && (now < 0 || now > uint.MaxValue)) return false;
            var occupied = units.Values.Select(u => u.Position).ToHashSet();
            int first = box * stride;
            int end = first + Math.Min(capacities.GetValueOrDefault(box), stride);
            for (int pos = first; pos < end && remaining > 0; pos++)
            {
                if (occupied.Contains((ushort)pos)) continue;
                ulong id;
                do id = BitConverter.ToUInt64(RandomNumberGenerator.GetBytes(sizeof(ulong)));
                while (id == 0 || staged.ContainsKey(id));
                ushort amount = (ushort)Math.Min(remaining, item.Limit);
                var unit = item.Create(id, (ushort)pos, amount, item.Timed ? (uint)now : 0);
                staged.Add(id, unit);
                messages.Add(new InventoryAdd(unit));
                remaining -= amount;
            }
            if (remaining > 0) return false;
        }

        messages.Add(new InventoryReceived((ushort)template, (ushort)count, (byte)notice));
        units = staged;
        Messages.AddRange(messages);
        return true;
    }

    public byte[] Save(byte[] save)
    {
        var updates = units.Values.Where(u => original.TryGetValue(u.Id, out var old) && old != u);
        var added = units.Values.Where(u => !original.ContainsKey(u.Id));
        return SavedInventory.Update(save, updates, added);
    }
}
