namespace Server;

public sealed record RevivalAttributeChange(int Index, int Value);
public sealed record RevivalResult(byte[] Save, IReadOnlyList<RevivalAttributeChange> Changes,
    int HealthLimit, int ManaLimit, int StaminaLimit);

/// <summary>Offline equivalent of field_combat.revive_at_portal after combat limits are resolved.</summary>
public static class RevivalLocation
{
    public static RevivalResult AtPortal(byte[] save, IReadOnlySet<int> supportedLevels,
        Func<int,int,IReadOnlyList<string>?> row) => Relive(save, attributes =>
            VitalLimits.ForPortal(attributes, EquipmentRuntime.FlatEquipmentAttributes(row, save)), supportedLevels);

    public static RevivalResult Relive(byte[] save,
        Func<IReadOnlyDictionary<int,int>,(int Health,int Mana,int Stamina)> resolveLimits,
        IReadOnlySet<int> supportedLevels)
    {
        ArgumentNullException.ThrowIfNull(save);
        ArgumentNullException.ThrowIfNull(resolveLimits);
        ArgumentNullException.ThrowIfNull(supportedLevels);
        var attributes = SaveDocument.Parse(save).Cells(10);
        if (!attributes.TryGetValue(7, out int hp) || hp != 0 ||
            !attributes.TryGetValue(1, out int level) || !supportedLevels.Contains(level))
            throw new InvalidDataException("not a fallen starter");
        var limits = resolveLimits(attributes);
        if (limits.Health < 0 || limits.Mana < 0 || limits.Stamina < 0)
            throw new InvalidDataException("invalid vital limit");
        var desired = new Dictionary<int,int>
        {
            [7] = Math.Max(1, limits.Health / 5),
            [8] = limits.Mana / 5,
            [10] = limits.Stamina / 5
        };
        var changes = desired.Where(p => attributes.GetValueOrDefault(p.Key) != p.Value)
            .Select(p => new RevivalAttributeChange(p.Key,p.Value)).ToArray();
        var delta = changes.ToDictionary(c=>c.Index,c=>c.Value);
        byte[] updated = delta.Count == 0 ? save : SavedPlayerState.UpdateAttributes(save,delta);
        updated = SavedLocation.SetDeadArea(updated,0);
        return new(updated,changes,limits.Health,limits.Mana,limits.Stamina);
    }
}
