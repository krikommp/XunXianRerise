namespace XunXian.Protocol;

public sealed record LobbyLine(int Line, string? Name = null);

public enum WorldLoadMode : byte
{
    SavedSnapshot = 0,
    ClientSnapshot = 1
}

public readonly record struct CharacterSaveSnapshot(byte[] data)
{
    internal byte[] Data { get; } = data;
}

public sealed record WorldLoad(CharacterSaveSnapshot Snapshot, WorldLoadMode Mode, byte Flag = 0, int Value = 0) : ServerMessage;

public sealed record GmsLoginReply(byte ResultCode, uint? ClientId, ulong? AccountId) : ServerMessage;

public sealed record GmsLineList(IReadOnlyList<LobbyLine> Entries) : ServerMessage
{
    public GmsLineList(int line, string? name = null) : this([new(line, name)]) { }
}
public sealed record GmsCharInfoReply(byte ResultCode, ulong? CharacterId) : ServerMessage;
public sealed record GmsCharacterListEntry(ulong CharacterId, CharacterSaveSnapshot Snapshot, bool OriginalClient = false) : ServerMessage;
public sealed record GmsCreateCharacterResult(bool Success) : ServerMessage;
public sealed record GmsSelectCharReply(byte ResultCode, long CharacterId) : ServerMessage;
public sealed record GmsSelectLineResult(bool Success) : ServerMessage;
public sealed record GmsStartVerification(int TransactionId) : ServerMessage;
public sealed record GmsStartResult(byte ResultCode, ushort? QueueSize) : ServerMessage;
public sealed record GmsEndGameReply(bool Ok) : ServerMessage;
internal sealed record WorldReturnToSelectionNotice : ServerMessage;
public sealed record PrivateChatDelivery(string Sender, string Text, int Vip = 0) : ServerMessage;
