using System.Text;

namespace Server;

// One cache per immutable resource set. Discard when reloading configuration.
public sealed class NpcDefinitions(ResourceCatalog catalog)
{
    private readonly Dictionary<int,NpcDefinition?> entries = [];


    private string? Field(int table, int key, int column)
    {
        var result = catalog.Lookup(table, key, column);
        if (result.Status is not ("ok" or "empty")) return null;
        return result.Text;
    }

    private const int FightColumn=4;
    internal (uint Defense,uint Resistance) Defenses(int template)
    {
        var fight=KeyIndex.Decimal(Field(82,template,FightColumn) ?? "") ?? throw new InvalidDataException("missing NPC fight");
        int Stat(int column)=>KeyIndex.Decimal(Field(88,fight,column) ?? "") ?? throw new InvalidDataException("missing NPC defense");
        return (checked((uint)Math.Max(0,2L*Stat(7)+Stat(14))),(uint)Math.Max(0,Stat(15)));
    }

    internal int MaxHealth(int template)
    {
        if (KeyIndex.Decimal(Field(82,template,FightColumn) ?? "") is int fight &&
            KeyIndex.Decimal(Field(88,fight,24) ?? "") is int hp && hp>0) return hp;
        throw new InvalidDataException("missing NPC health");
    }

    internal LootRange LootRange(byte[] save,int target)
    {
        if(!SaveDocument.Parse(save).Cells(10).TryGetValue(0,out var model)) throw new InvalidDataException("missing model");
        return new(WorldDefines.LootReach(catalog),Radius(model),Radius(target));
    }

    internal float Radius(int template)
    {
        if (Resolve(template) is not {} npc || !float.TryParse(Field(83,npc.Appearance,24),
            System.Globalization.NumberStyles.Float,System.Globalization.CultureInfo.InvariantCulture,out var radius) || !float.IsFinite(radius))
            throw new InvalidDataException("invalid character size");
        return radius;
    }

    public NpcDefinition? Resolve(int template)
    {
        if (!entries.TryGetValue(template, out var value)) entries[template] = value = Load(template);
        return value;
    }

    private NpcDefinition? Load(int template)
    {
        int? Number(int column) => Field(82, template, column)?.Trim() switch
        {
            null => null, "" => 0, var text => KeyIndex.Decimal(text)
        };
        if (Field(82, template, 0) is not string name || Number(2) is not int level ||
            Number(FightColumn) is not int fight || Number(5) is not int appearance || Field(83, appearance, 1) == null) return null;
        int? ratio = null;
        if (fight != 0 && KeyIndex.Decimal(Field(88, fight, 1) ?? "") is int effective)
        {
            level = effective;
            if (KeyIndex.Decimal(Field(88, fight, 25) ?? "") is int mana) ratio = mana > 0 ? 100 : 0;
        }
        return new(template, appearance, name, level, ratio);
    }
}
