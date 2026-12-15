using static Server.EquipmentRuntime;

namespace Server;

public static class EquipmentAppearance
{
    public const int ModelTable = 141;
    // Native B4 wire order. Only these three slots have avatar overrides.
    static readonly ushort[] BattlePositions = [1800, 1804, 1805, 1806, 1807, 1810, 1811, 1803];
    static readonly Dictionary<int, (int Flag, ushort Position)> Avatars = new()
    {
        [0] = (298, 1815), [7] = (299, 1816), [4] = (300, 1819)
    };

    public static ushort[] PlayerEquipmentAppearance(Func<int, int, IReadOnlyList<string>?> row,
        byte[] save, int modelId)
    {
        var flags = SavedPlayerState.UnlockedFlags(SaveDocument.Parse(save));
        Dictionary<ushort, ushort> equipped = [];
        foreach (var unit in SavedInventory.Read(save).Units.Values)
            if (Equipped(unit) && (unit.Position > 1810 || HasWear(unit)))
                equipped[unit.Position] = unit.Template;

        var model = row(ModelTable, modelId);
        if (model is { Count: < 3 }) throw new InvalidDataException("missing model defaults");
        int?[] defaults = model == null ? [] : Values(model[2]);
        var appearance = new ushort[BattlePositions.Length];
        for (int i = 0; i < appearance.Length; i++)
        {
            ushort position = BattlePositions[i];
            if (Avatars.TryGetValue(i, out var avatar) && flags.Contains(avatar.Flag) && equipped.ContainsKey(avatar.Position))
                position = avatar.Position;
            int value;
            if (equipped.TryGetValue(position, out ushort template))
            {
                var item = row(ItemTable, template);
                if (item is { Count: < 6 }) throw new InvalidDataException("missing item appearance");
                value = item == null ? 0 : Optional(item[5]);
            }
            else value = i >= defaults.Length ? 0 : defaults[i] ?? throw new FormatException("Empty model default");
            appearance[i] = unchecked((ushort)value);
        }
        return appearance;
    }
}
