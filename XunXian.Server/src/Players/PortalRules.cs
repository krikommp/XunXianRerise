namespace Server;

public sealed record PortalRules(IReadOnlySet<int> Levels, Func<int,int,IReadOnlyList<string>?> Row)
{
    internal (int Level,int Health,int Mana,int Stamina) Resolve(byte[] save)
    {
        var attrs = SaveDocument.Parse(save).Cells(10);
        if (!attrs.TryGetValue(7,out int hp) || hp != 0 || !attrs.TryGetValue(1,out int level) || !Levels.Contains(level))
            throw new InvalidDataException("not a fallen starter");
        try
        {
            var limits = VitalLimits.ForPortal(attrs,EquipmentRuntime.FlatEquipmentAttributes(Row,save));
            return (level,limits.Health,limits.Mana,limits.Stamina);
        }
        catch (Exception ex) when (ex is KeyNotFoundException or OverflowException or FormatException or ArgumentOutOfRangeException or IndexOutOfRangeException)
        {
            throw new InvalidDataException("invalid vital input",ex);
        }
    }
}

public sealed partial class SavedScene
{
    public string ReviveAtPortal(SceneMember member, ulong revision, ulong operation, PortalRules rules)
    {
        Check(member);
        ArgumentNullException.ThrowIfNull(rules);
        return world.EditSave(member.Id,member.Generation,revision,operation,$"relive",rules);
    }
}
