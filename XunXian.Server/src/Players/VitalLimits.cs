namespace Server;

public static class VitalLimits
{
    // Portal revival uses the base limits without transient combat effects.
    public static (int Health,int Mana,int Stamina) ForPortal(IReadOnlyDictionary<int,int> attrs,
        IReadOnlyDictionary<int,int> gear)
    {
        checked
        {
            int hp = 10 * (attrs[4] + gear[1]) + attrs.GetValueOrDefault(12);
            int mana = attrs.GetValueOrDefault(33) == 2 || attrs[42] == 10 ? 0 :
                10 * (attrs[5] + gear[2]) + attrs.GetValueOrDefault(13);
            int stamina = ((attrs[6] + gear[3]) >> 1) + attrs.GetValueOrDefault(15);
            return (hp, mana, stamina);
        }
    }
}
