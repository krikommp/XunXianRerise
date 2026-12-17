using Server;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineGame
{
    private readonly IReadOnlySet<int>? clientSyncAttributeIds;

    public void ResolveLoginCharacter(OnlinePlayer player, ulong account, byte? routedLine)
    {
        player.AccountId = account;
        player.CharacterId = Characters.Resolve(account);
        player.GzsIndex = Characters.Read(account, player.CharacterId) is { } save
            ? SavedLocation.Read(SaveDocument.Parse(save)).Line ?? 0
            : routedLine ?? Lines?.Default ?? 1;
    }

    public byte[]? RestoreLobbyCharacter(OnlinePlayer player, ulong character)
    {
        var save = Characters.Read(player.AccountId, character);
        if (save == null) return null;
        player.CharacterId = character;
        player.Restore(save, tables);
        return save;
    }

    public void RestoreLobbyCharacter(OnlinePlayer player, CharacterCreation created)
    {
        player.CharacterId = created.CharacterId;
        player.Restore(created.Save, tables);
    }

    public OnlineEntry? Start(OnlinePlayer candidate, byte[] save, double sight, byte? selectedLine,
        bool useNativeWorldFeatures)
    {
        candidate.UsesNativeWorldFeatures = useNativeWorldFeatures;
        var entry = Resume(candidate.AccountId, candidate.CharacterId, save, sight, selectedLine)
            ?? Enter(candidate, save, sight, selectedLine);
        if (entry != null) entry.Player.UsesNativeWorldFeatures = useNativeWorldFeatures;
        return entry;
    }

    public PlayerAttribute[] EntryAttributes(OnlineEntry entry) => PlayerAttributes.Read(entry.Save)
        .Where(attribute => clientSyncAttributeIds == null || clientSyncAttributeIds.Contains(attribute.Key))
        .OrderBy(attribute => attribute.Key)
        .Select(attribute => new PlayerAttribute((ushort)attribute.Key, attribute.Value))
        .ToArray();
}
