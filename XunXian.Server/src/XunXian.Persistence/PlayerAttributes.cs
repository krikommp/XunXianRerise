using Server;

namespace XunXian.Persistence;

public static class PlayerAttributeIds
{
    public const int PropertyId = 10;
    public const int Model = 0;
    public const int Level = 1;
    public const int Strength = 3;
    public const int Constitution = 4;
    public const int Spirit = 5;
    public const int Health = 7;
    public const int Mana = 8;
    public const int Stamina = 9; // Legacy name for key 9; use Rage for new callers.
    // Property 10: Python native_gateway_server changes rage at 9; trial_combat restores stamina at 10.
    public const int Rage = 9;
    public const int CurrentStamina = 10;
    public const int ResourceKind = 33;
    public const int Money = 35;
    public const int Experience = 41;
    public const int Career = 42;
    public const int LineFlag = 58;
    public const int GzsIndex = 59;
}

public static class PlayerAttributes
{
    public static IReadOnlyDictionary<int, int> Read(byte[] blob) =>
        SaveDocument.Parse(blob).Cells(PlayerAttributeIds.PropertyId);

    public static IReadOnlyDictionary<int, int> Read(SaveDocument doc) =>
        doc.Cells(PlayerAttributeIds.PropertyId);
}
