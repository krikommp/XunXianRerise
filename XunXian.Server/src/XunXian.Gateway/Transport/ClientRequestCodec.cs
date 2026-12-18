using System.Buffers.Binary;
using XunXian.Protocol;

namespace XunXian.Gateway.Transport;

public static partial class NativeAppCodecs
{
    public static IClientRequest? DecodeClientRequest(int channel, ReadOnlySpan<byte> message, int line, bool inWorld)
    {
        if (channel == 1 && inWorld && message is [0x01, 0x01, ..])
            return DecodePrivateChatReq(message);
        if (channel != 0 || message is not [RouteChannelNormal or RouteChannelHigh, _, _, ..]) return null;

        var route = UnwrapClientRoute(message);
        if (route.RouteIndex == RouteGms) return DecodeLobby(route.Body);
        if (!inWorld || (route.RouteIndex != RouteCurrentGzs && route.RouteIndex != line)) return null;
        return DecodeWorld(route.Body);
    }

    public static byte[] EncodeForClient(byte[] payload, int channel, bool originalClient)
    {
        if (!originalClient || channel != 0 || payload is not [0x71, _, ..]) return payload;
        var result = payload.ToArray();
        result[0] = 0x70;
        return result;
    }

    private static ILobbyRequest? DecodeLobby(ReadOnlySpan<byte> body) => body switch
    {
        [0x03, ..] => DecodeGmsLoginReq(body),
        [0x07, ..] => new ListLines(),
        [0x04, 0x01, ..] => new CharacterInfo(),
        [0x04, 0x03, ..] => DecodeGmsCreateCharReq(body),
        [0x04, 0x04, ..] => DecodeGmsSelectCharReq(body),
        [0x08, var line, ..] => new SelectLine(line),
        [0x18, ..] => new StartGame(),
        [0x05, ..] => new ConfirmStart(DecodeGmsConfirmStartReq(body)),
        _ => null
    };

    private static IClientRequest? DecodeWorld(ReadOnlySpan<byte> body) => body switch
    {
        [0x49, _, _] => new SelectTarget(BinaryPrimitives.ReadUInt16LittleEndian(body[1..])),
        [0x47, var method] when method <= 6 => new ChangeMoveMethod(method),
        [0x4A, 0x02, ..] when body.Length == 52 => DecodeWorldSkillTask(body),
        [0x4A, 0x07, ..] when body.Length == 28 => new OpenLoot(DecodeWorldTask(body).WPara),
        [0x4A, 0 or 4, ..] when body.Length == 28 => DecodeWorldTask(body),
        [0x29, ..] when body.Length == 9 => DecodeCommand(body),
        [0x2C, 0x01, _, _, _, _] => new ReturnToSelection(DecodeWorldReturnToSelection(body)),
        _ => null
    };

    // The move command uses a third word. Item use reads the final byte as an argument.
    private static IClientRequest? DecodeCommand(ReadOnlySpan<byte> body)
    {
        ushort first = BinaryPrimitives.ReadUInt16LittleEndian(body[2..]);
        ushort second = BinaryPrimitives.ReadUInt16LittleEndian(body[4..]);
        return body[1] switch
        {
            0x02 => new AcceptQuest(first),
            0x06 => new CompleteQuest(first),
            0x0A => new MoveItem(first, second) { Quantity = BinaryPrimitives.ReadUInt16LittleEndian(body[6..]) },
            0x0B => new UseItem(first) { Target = second, Argument = body[8] },
            0x0E => new TakeAllLoot(),
            0x1B => new ReviveAtPortal(first),
            0x23 => new CancelState(first),
            0x2C => new ToggleAvatar(second) { Position = first },
            _ => null
        };
    }

    public static byte[] EncodeCreateCharacterResult(bool success) => [0x70, 0x04, 0x03, success ? (byte)0 : (byte)1];
    public static byte[] EncodeSelectLineResult(bool success) => [0x70, 0x08, success ? (byte)1 : (byte)0];
}
