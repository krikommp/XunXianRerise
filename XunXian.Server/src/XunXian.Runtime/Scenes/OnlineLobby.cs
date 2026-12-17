using Server;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Runtime.Scenes;

public sealed record LobbyLine(int Line, string? Name = null);

public sealed partial class OnlineGame
{
    private readonly IReadOnlySet<int>? clientSyncAttributeIds;

    public LobbyLine[] ListLobbyLines(OnlinePlayer player, byte? routedLine)
    {
        if (routedLine == null && Lines is { } lines)
            return lines.All.OrderByDescending(line => line.WireIndex == lines.Default)
                .Select(line => new LobbyLine(line.WireIndex, line.Name)).ToArray();

        int line = routedLine ?? player.GzsIndex;
        return [new(line, Lines?.Name(checked((byte)line)))];
    }

    public CharacterCreation? CreateLobbyCharacter(OnlinePlayer player, byte? routedLine, string name, byte line,
        int model, int career)
    {
        if (Characters.Setup is not { } setup ||
            !MaySelectLobbyLine(line, setup.SceneId, checked((byte)player.GzsIndex), routedLine))
            return null;

        return Characters.Create(player.AccountId, name, line, model, career);
    }

    public bool MaySelectLobbyLine(OnlinePlayer player, byte line, byte? routedLine) =>
        MaySelectLobbyLine(line, checked((ushort)player.SceneId), (byte)player.GzsIndex, routedLine);

    private bool MaySelectLobbyLine(byte line, ushort map, byte storedLine, byte? routedLine) =>
        (routedLine == null || line == routedLine) && MaySelect(line, map, storedLine);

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
