namespace Server;

// trial_combat.physical_noncritical / spell_noncritical, nonnegative inputs.
internal readonly record struct Strike(bool Spell,uint Base,ushort Percent,ushort Luck,ushort Scaling=100);

internal static class SkillDamage
{
    internal static uint Physical(uint power,ushort luck,uint flat,ushort percent,uint defense,ushort level,ushort factor)
    {
        UInt128 attack=flat+(UInt128)power*luck*percent/10000u;
        ulong reduction=defense*11000UL/(defense+(ulong)level*factor+100);
        return Reduce(attack,Math.Min(10000UL,reduction));
    }

    internal static uint Spell(uint effect,ushort scaling,uint flat,ushort luck,ushort percent,uint resist,ushort level,ushort factor)
    {
        UInt128 attack=((UInt128)effect*scaling/100u+(UInt128)flat*luck/100u)*percent/100u;
        return Reduce(attack,resist*10000UL/(resist+(ulong)level*factor+20));
    }

    internal static int Calculate(Strike strike,AttackStats player,(uint Defense,uint Resistance) target)
    {
        uint damage=strike.Spell
            ? Spell(player.Effect,strike.Scaling,strike.Base,strike.Luck,strike.Percent,target.Resistance,player.Level,player.SpellFactor)
            : Physical(player.Power,strike.Luck,strike.Base,strike.Percent,target.Defense,player.Level,player.PhysicalFactor);
        return (int)Math.Min(damage,int.MaxValue);
    }

    private static uint Reduce(UInt128 attack,ulong reduction)
    {
        var damage=attack*(10000UL-reduction)/10000u;
        return damage>uint.MaxValue ? uint.MaxValue : (uint)damage;
    }
}
