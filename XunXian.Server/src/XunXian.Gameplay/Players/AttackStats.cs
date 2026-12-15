namespace Server;

// Ordinary unbuffed player projection from trial_combat.hit and combat_effects.player_physical_power.
internal readonly record struct AttackStats(ushort Level,uint Power,uint Effect,ushort PhysicalFactor,ushort SpellFactor)
{
    internal static AttackStats Read(byte[] save,SceneRules rules)
    {
        var attributes=SaveDocument.Parse(save).Cells(10);
        if (attributes.GetValueOrDefault(7)<=0) throw new InvalidOperationException("actor_dead");
        var level=checked((ushort)attributes.GetValueOrDefault(1));
        var factors=rules.DamageFactors(level);
        var gear=EquipmentRuntime.FlatEquipmentAttributes(rules.Row,save);
        long strength=(long)attributes.GetValueOrDefault(3)+gear[0];
        long spirit=(long)attributes.GetValueOrDefault(5)+gear[2];
        uint power=checked((uint)Math.Max(0,Math.Max(0,strength+level)/5+gear[14]));
        return new(level,power,(uint)(Math.Max(0,spirit)/10),factors.Physical,factors.Spell);
    }
}
