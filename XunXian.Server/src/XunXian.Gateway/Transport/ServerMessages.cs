using XunXian.Gateway.Session;
using XunXian.Protocol;

namespace XunXian.Gateway.Transport;

public sealed record GmsLineEntry(int Line, string? Name = null);
public sealed record GmsLineList(IReadOnlyList<GmsLineEntry> Entries) : ServerMessage
{
    public GmsLineList(int line, string? name = null) : this([new(line, name)]) { }
}
public sealed record GmsCharacterPreview(ulong CharacterId, CharacterSaveSnapshot Snapshot, bool OriginalClient = false) : ServerMessage;
public sealed record GmsCreateCharacterResult(bool Success) : ServerMessage;
public sealed record GmsSelectLineResult(bool Success) : ServerMessage;
public sealed record GmsStartVerification(int TransactionId) : ServerMessage;
internal sealed record WorldReturnToSelectionNotice : ServerMessage;
public sealed record PrivateChatDelivery(string Sender, string Text, int Vip = 0) : ServerMessage;

public static partial class NativeAppCodecs
{
    public static byte[] EncodeServerMessage(ServerMessage message) => message switch
    {
        GmsLoginReply(var result, uint client, ulong account) => EncodeGmsLoginReply(result, client, account),
        GmsLoginReply => throw new ArgumentException("LOGIN reply requires a client and account ID", nameof(message)),
        GmsLineList lines => GatewayLobby.EncodeLineList(lines),
        GmsCharacterPreview preview => GatewayLobby.EncodeCharacterPreview(preview),
        GmsCharInfoReply(var result, var character) => EncodeGmsCharInfoReply(result, character.GetValueOrDefault()),
        GmsCreateCharacterResult(var success) => EncodeCreateCharacterResult(success),
        GmsSelectCharReply(var result, var character) => EncodeGmsSelectCharReply(result, character),
        GmsSelectLineResult(var success) => EncodeSelectLineResult(success),
        GmsStartVerification(var transaction) => EncodeGmsStartVerify(transaction),
        GmsStartResult(var result, var queueSize) => EncodeGmsStartResult(result, queueSize),
        GmsEndGameReply(var ok) => EncodeGmsEndGameReply(ok),
        WorldReturnToSelectionNotice => [0x71, 0xC9, 0x01, 0x01],
        PrivateChatDelivery(var sender, var text, var vip) => EncodePrivateChatDelivery(sender, text, vip),
        _ => GatewayWorldEntry.Encode(message)
    };

    public static byte[] EncodeForClient(ServerMessage message, int channel, bool originalClient)
    {
        var payload = EncodeServerMessage(message);
        if (originalClient && channel == 0 && payload is [0x71, _, ..]) payload[0] = 0x70;
        return payload;
    }
}
