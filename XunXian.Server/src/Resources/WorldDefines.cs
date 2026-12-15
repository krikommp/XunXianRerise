using System.Globalization;
using System.Text;

namespace Server;

public sealed record NpcLifetime(float EmptySeconds, float LootSeconds);

// etc/define.txt. trial_combat.py loads both residence times as float32.
internal static class WorldDefines
{
    internal const int Table = 23, ValueColumn = 1, WashiFeeKey = 481;

    internal static int WashiFee(string root)
    {
        var cell = KeyIndex.RegisteredField(root, Table, WashiFeeKey, ValueColumn);
        return cell == null ? 0 : KeyIndex.Decimal(Encoding.UTF8.GetString(cell)) ?? 0;
    }

    internal static int RewardDistance(ResourceCatalog catalog)
    {
        var field=catalog.Lookup(Table,57,ValueColumn);
        if(field.Status!="ok") throw new InvalidDataException("missing reward distance");
        return field.Integer
            ?? throw new InvalidDataException("invalid reward distance");
    }

    internal static float MetresPerYard(ResourceCatalog catalog) => Number(catalog,3);
    internal static float LootReach(ResourceCatalog catalog) => Number(catalog,123);
    internal static NpcLifetime Lifetime(ResourceCatalog catalog) => new(Number(catalog,74),Number(catalog,73));

    private static float Number(ResourceCatalog catalog,int key)
    {
            var field = catalog.Lookup(Table,key,ValueColumn);
            if (field.Status != "ok") throw new InvalidDataException($"define {key}: {field.Status}");
            var text = field.Text?.Trim() ?? throw new InvalidDataException("invalid define encoding");
            if (text.Contains('\0') || !double.TryParse(text,NumberStyles.Float,CultureInfo.InvariantCulture,out var value)
                || !float.IsFinite((float)value)) throw new InvalidDataException($"invalid duration {key}");
            return (float)value;

    }
}
