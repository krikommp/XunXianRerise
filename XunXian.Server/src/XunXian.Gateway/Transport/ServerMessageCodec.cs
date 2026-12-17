using XunXian.Gateway.Session;
using XunXian.Protocol;

namespace XunXian.Gateway.Transport;

public static partial class NativeAppCodecs
{
    public static byte[] EncodeServerMessage(ServerMessage message) => message switch
    {
        GmsLoginReply(var result, uint client, ulong account) => EncodeGmsLoginReply(result, client, account),
        GmsLoginReply => throw new ArgumentException("LOGIN reply requires a client and account ID", nameof(message)),
        GmsLineList lines => GatewayLobby.EncodeLineList(lines),
        GmsCharacterListEntry preview => GatewayLobby.EncodeCharacterListEntry(preview),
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
