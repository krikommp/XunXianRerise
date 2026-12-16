using System.Buffers.Binary;
using System.Text;
using System.Text.RegularExpressions;
using XunXian.Protocol;

namespace XunXian.Gateway.Transport;

public sealed record GmsLoginRequest(
    string Account,
    string Password,
    string AuthCode,
    byte[] Extension,
    string CharacterPasswordMd5,
    string UserInfo,
    bool NewVersion) : ILobbyRequest;

public sealed record GmsLoginReply(byte ResultCode, uint? ClientId, ulong? AccountId) : ServerMessage;

public sealed record GmsCharInfoReply(byte ResultCode, ulong? CharacterId) : ServerMessage;

public sealed record GmsCreateCharRequest(string Name, byte Career, ushort Model, ushort Reserved, byte Line) : ILobbyRequest;

public sealed record GmsSelectCharRequest(long CharacterId, string CharacterPasswordMd5) : ILobbyRequest;

public sealed record GmsSelectCharReply(byte ResultCode, long CharacterId) : ServerMessage;

public sealed record GmsStartResult(byte ResultCode, ushort? QueueSize) : ServerMessage;

public sealed record WorldTaskCommand(byte Task, ushort WPara, float X, float Y, float Z, ulong AreaId, bool Predicted = false) : IClientRequest
{
    public bool StopsMovement => Task == 0;
    public bool StartsMovement => Task == 4;
}

public sealed record WorldSkillTaskCommand(
    ushort SkillId,
    ushort TargetId,
    (float X, float Y, float Z) Position,
    ulong AreaId,
    (float X, float Y, float Z) AimXyz,
    ulong AimNavigation,
    uint ClientTick) : IClientRequest;

public sealed record PrivateChatMessage(string PeerName, string Text) : IClientRequest;

public readonly ref struct ClientRouteFrame(byte channelByte, byte routeIndex, ReadOnlySpan<byte> body)
{
    public byte ChannelByte { get; } = channelByte;
    public byte RouteIndex { get; } = routeIndex;
    public ReadOnlySpan<byte> Body { get; } = body;
}

public static partial class NativeAppCodecs
{
    public const byte RouteChannelNormal = 0x66;
    public const byte RouteChannelHigh = 0x67;
    public const byte RouteGms = 0x1E;
    public const byte RouteCurrentGzs = 0xFF;
    public const byte MaxExplicitGzsRoute = 0x33;

    private static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936) ?? Gb18030;
    private static readonly byte[] AutoHeader = [0x00, 0x02, 0x00, 0x02, 0x00];

    public static byte[] WrapClientRoute(byte routeIdx, ReadOnlySpan<byte> body, bool highPriority = false)
    {
        if (routeIdx is not (RouteGms or RouteCurrentGzs) && routeIdx > MaxExplicitGzsRoute)
            throw new WireException($"unsupported XCLS2 route index {routeIdx}");
        if (body.IsEmpty) throw new WireException("routed business body must be non-empty");
        var buf = new byte[2 + body.Length];
        buf[0] = highPriority ? RouteChannelHigh : RouteChannelNormal;
        buf[1] = routeIdx;
        body.CopyTo(buf.AsSpan(2));
        return buf;
    }

    public static ClientRouteFrame UnwrapClientRoute(ReadOnlySpan<byte> payload)
    {
        if (payload.Length < 3 || (payload[0] != RouteChannelNormal && payload[0] != RouteChannelHigh))
            throw new WireException("expected 0x66/0x67 client route prefix");
        byte routeIdx = payload[1];
        if (routeIdx is not (RouteGms or RouteCurrentGzs) && routeIdx > MaxExplicitGzsRoute)
            throw new WireException($"invalid XCLS2 route index {routeIdx}");
        return new(payload[0], routeIdx, payload[2..]);
    }

    private static byte[] EncodeShortString(string value, int maxBytes, Encoding? enc = null)
    {
        var raw = (enc ?? Encoding.ASCII).GetBytes(value);
        if (raw.Length > Math.Min(255, maxBytes) || raw.Contains((byte)0))
            throw new WireException("short string invalid");
        var buf = new byte[1 + raw.Length];
        buf[0] = (byte)raw.Length;
        raw.CopyTo(buf, 1);
        return buf;
    }

    private static (string Value, int NextOffset) DecodeShortString(ReadOnlySpan<byte> raw, int offset, int maxBytes, Encoding? enc = null)
    {
        if (offset >= raw.Length) throw new WireException("truncated short string length");
        int len = raw[offset];
        if (len > maxBytes || offset + 1 + len > raw.Length)
            throw new WireException("short string out of bounds");
        var slice = raw.Slice(offset + 1, len);
        if (slice.Contains((byte)0)) throw new WireException("NUL inside short string");
        return ((enc ?? Encoding.ASCII).GetString(slice), offset + 1 + len);
    }

    private static void WritePropString(MemoryStream ms, ushort field, string value, int maxBytes)
    {
        var raw = Encoding.ASCII.GetBytes(value);
        if (raw.Length > maxBytes) throw new WireException("VData property string exceeds limit");
        Span<byte> hdr = stackalloc byte[3];
        hdr[0] = 1;
        BinaryPrimitives.WriteUInt16LittleEndian(hdr[1..], field);
        ms.Write(hdr);
        ms.Write(NativeTransport.EncodeVn2(raw.Length));
        ms.Write(raw);
    }

    public static byte[] EncodeGmsLoginReq(
        string account,
        string password,
        string authCode = "",
        string characterPasswordMd5 = "",
        string userInfo = "",
        bool newVersion = false)
    {
        if (!AccountNameRegex().IsMatch(account) || string.IsNullOrEmpty(password))
            throw new WireException("valid account (2-18 chars) and non-empty password required");

        using var vdata = new MemoryStream();
        vdata.Write(AutoHeader);
        WritePropString(vdata, 0, password, 4096);
        WritePropString(vdata, 1, authCode, 4096);
        WritePropString(vdata, 3, characterPasswordMd5, 33);
        WritePropString(vdata, 4, userInfo, 4096);
        vdata.Write([1, 5, 0, (byte)(newVersion ? 1 : 0), 0xFF]);
        var stream = vdata.ToArray();
        if (stream.Length > 1024) throw new WireException("LOGIN VData exceeds 1024-byte native decoder buffer");

        using var msg = new MemoryStream();
        msg.WriteByte(0x03);
        msg.Write(EncodeShortString(account, 63));
        msg.Write(NativeTransport.EncodeVn2(stream.Length));
        msg.Write(stream);
        return msg.ToArray();
    }

    public static GmsLoginRequest DecodeGmsLoginReq(ReadOnlySpan<byte> body)
    {
        if (body.IsEmpty || body[0] != 0x03) throw new WireException("not a GMS LOGIN request");
        var (account, pos) = DecodeShortString(body, 1, 63);
        var (vlen, spos0) = NativeTransport.DecodeVn2(body, pos);
        if (spos0 + vlen != body.Length || vlen > 1024)
            throw new WireException("LOGIN VData boundary invalid");

        var stream = body[spos0..];
        if (stream.Length < 5 || !stream[..5].SequenceEqual(AutoHeader))
            throw new WireException("LOGIN AUTO header mismatch");

        int spos = 5;
        var props = new Dictionary<int, string>();
        bool newVersion = false;
        var extension = new byte[8];

        while (spos < stream.Length)
        {
            byte tag = stream[spos];
            if (tag == 0xFF && spos == stream.Length - 1) break;
            if (spos + 3 > stream.Length) throw new WireException("invalid LOGIN property tag");
            ushort field = BinaryPrimitives.ReadUInt16LittleEndian(stream.Slice(spos + 1, 2));
            spos += 3;
            byte expectedTag = field == 2 ? (byte)0x20 : (byte)1;
            if (tag != expectedTag) throw new WireException($"invalid LOGIN property tag for field {field}");

            if (field == 2)
            {
                while (spos < stream.Length)
                {
                    byte op = stream[spos++];
                    if (op == 0x21) break;
                    if (op is not (0x22 or 0x23)) throw new WireException("invalid LOGIN extension operation");
                    var (index, next1) = NativeTransport.DecodeVn2(stream, spos);
                    spos = next1;
                    int count = 1;
                    if (op == 0x23)
                    {
                        var (c, next2) = NativeTransport.DecodeVn2(stream, spos);
                        count = c;
                        spos = next2;
                    }
                    if (index == 0 || count == 0 || index - 1 + count > extension.Length || spos + count > stream.Length)
                        throw new WireException("invalid LOGIN extension bounds");
                    stream.Slice(spos, count).CopyTo(extension.AsSpan(index - 1, count));
                    spos += count;
                }
            }
            else if (field == 5)
            {
                if (spos >= stream.Length) throw new WireException("truncated LOGIN bool field 5");
                newVersion = stream[spos++] != 0;
            }
            else if (field is 0 or 1 or 3 or 4)
            {
                var (plen, nextPos) = NativeTransport.DecodeVn2(stream, spos);
                spos = nextPos;
                if (spos + plen > stream.Length) throw new WireException("truncated LOGIN string field");
                props[field] = Encoding.Latin1.GetString(stream.Slice(spos, plen));
                spos += plen;
            }
            else
            {
                throw new WireException($"unsupported LOGIN property index {field}");
            }
        }

        return new GmsLoginRequest(
            account,
            props.GetValueOrDefault(0, ""),
            props.GetValueOrDefault(1, ""),
            extension,
            props.GetValueOrDefault(3, ""),
            props.GetValueOrDefault(4, ""),
            newVersion);
    }

    public static byte[] EncodeGmsLoginReply(byte resultCode, uint clientId, ulong accountId)
    {
        using var stream = new MemoryStream();
        stream.Write(AutoHeader);
        stream.Write([1, 0, 0, resultCode]);
        stream.Write([1, 1, 0]);
        Span<byte> cid = stackalloc byte[4];
        BinaryPrimitives.WriteUInt32LittleEndian(cid, clientId);
        stream.Write(cid);
        stream.Write([1, 5, 0]);
        Span<byte> aid = stackalloc byte[8];
        BinaryPrimitives.WriteUInt64LittleEndian(aid, accountId);
        stream.Write(aid);

        var body = stream.ToArray();
        var lenBytes = NativeTransport.EncodeVn2(body.Length);
        var msg = new byte[2 + lenBytes.Length + body.Length];
        msg[0] = 0x70;
        msg[1] = 0x03;
        lenBytes.CopyTo(msg, 2);
        body.CopyTo(msg, 2 + lenBytes.Length);
        return msg;
    }

    public static GmsLoginReply DecodeGmsLoginReply(ReadOnlySpan<byte> msg)
    {
        if (msg.Length < 4 || msg[0] != 0x70 || msg[1] != 0x03)
            throw new WireException("not a 0x70 0x03 LOGIN reply");
        var (size, pos) = NativeTransport.DecodeVn2(msg, 2);
        if (pos + size > msg.Length) throw new WireException("invalid LOGIN reply envelope");
        var stream = msg.Slice(pos, size);
        if (stream.Length < 5 || !stream[..5].SequenceEqual(AutoHeader))
            throw new WireException("invalid LOGIN reply envelope");

        int spos = 5;
        byte? result = null;
        uint? clientId = null;
        ulong? accountId = null;
        while (spos < stream.Length && stream[spos] != 0xFF)
        {
            if (spos + 3 > stream.Length || stream[spos] != 1)
                throw new WireException("unsupported LOGIN reply property");
            ushort index = BinaryPrimitives.ReadUInt16LittleEndian(stream.Slice(spos + 1, 2));
            spos += 3;
            switch (index)
            {
                case 0: result = stream[spos]; spos += 1; break;
                case 1: clientId = BinaryPrimitives.ReadUInt32LittleEndian(stream.Slice(spos, 4)); spos += 4; break;
                case 5: accountId = BinaryPrimitives.ReadUInt64LittleEndian(stream.Slice(spos, 8)); spos += 8; break;
                case 2 or 3 or 7: spos += 4; break;
                case 4 or 6: spos += 2; break;
                default: throw new WireException("invalid LOGIN reply property field");
            }
        }
        if (!result.HasValue) throw new WireException("LOGIN reply missing required status");
        return new GmsLoginReply(result.Value, clientId, accountId);
    }

    public static byte[] EncodeGmsCharInfoReq() => [0x04, 0x01];

    public static byte[] EncodeGmsCharInfoReply(byte resultCode, ulong characterId = 0)
    {
        if (resultCode != 0) return [0x70, 0x04, 0x01, resultCode];
        var buf = new byte[12];
        buf[0] = 0x70; buf[1] = 0x04; buf[2] = 0x01; buf[3] = 0;
        BinaryPrimitives.WriteUInt64LittleEndian(buf.AsSpan(4, 8), characterId);
        return buf;
    }

    public static GmsCharInfoReply DecodeGmsCharInfoReply(ReadOnlySpan<byte> msg)
    {
        if (msg.Length < 4 || msg[0] != 0x70 || msg[1] != 0x04 || msg[2] != 0x01)
            throw new WireException("not a 0x70 0x04 0x01 CHARINFO reply");
        if (msg[3] == 0 && msg.Length == 12)
            return new GmsCharInfoReply(0, BinaryPrimitives.ReadUInt64LittleEndian(msg.Slice(4, 8)));
        if (msg[3] != 0 && msg.Length == 4)
            return new GmsCharInfoReply(msg[3], null);
        throw new WireException("CHARINFO reply length mismatch");
    }

    public static GmsCreateCharRequest DecodeGmsCreateCharReq(ReadOnlySpan<byte> body)
    {
        if (body.Length < 9 || body[0] != 0x04 || body[1] != 0x03)
            throw new WireException("not a 0x04 0x03 CREATE_CHARACTER request");
        var (name, pos) = DecodeShortString(body, 2, 31, Gbk);
        if (pos + 6 != body.Length)
            throw new WireException("CREATE_CHARACTER length mismatch");
        byte career = body[pos];
        ushort model = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(pos + 1, 2));
        ushort reserved = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(pos + 3, 2));
        byte line = body[pos + 5];
        return new GmsCreateCharRequest(name, career, model, reserved, line);
    }

    public static byte[] EncodeGmsSelectCharReq(long characterId, string characterPasswordMd5 = "")
    {
        if (characterId <= 0) throw new WireException("character_id must be positive");
        var pwd = EncodeShortString(characterPasswordMd5, 32);
        var buf = new byte[10 + pwd.Length];
        buf[0] = 0x04; buf[1] = 0x04;
        BinaryPrimitives.WriteInt64LittleEndian(buf.AsSpan(2, 8), characterId);
        pwd.CopyTo(buf, 10);
        return buf;
    }

    public static GmsSelectCharRequest DecodeGmsSelectCharReq(ReadOnlySpan<byte> body)
    {
        if (body.Length < 11 || body[0] != 0x04 || body[1] != 0x04)
            throw new WireException("not a SELECT_CHARACTER request");
        long id = BinaryPrimitives.ReadInt64LittleEndian(body.Slice(2, 8));
        var (pwd, pos) = DecodeShortString(body, 10, 32);
        if (pos != body.Length || id <= 0) throw new WireException("invalid SELECT_CHARACTER boundary or ID");
        return new GmsSelectCharRequest(id, pwd);
    }

    public static byte[] EncodeGmsSelectCharReply(byte resultCode, long characterId)
    {
        var buf = new byte[12];
        buf[0] = 0x70; buf[1] = 0x04; buf[2] = 0x04; buf[3] = resultCode;
        BinaryPrimitives.WriteInt64LittleEndian(buf.AsSpan(4, 8), characterId);
        return buf;
    }

    public static GmsSelectCharReply DecodeGmsSelectCharReply(ReadOnlySpan<byte> msg)
    {
        if (msg.Length != 12 || msg[0] != 0x70 || msg[1] != 0x04 || msg[2] != 0x04)
            throw new WireException("invalid SELECT_CHARACTER reply");
        return new GmsSelectCharReply(msg[3], BinaryPrimitives.ReadInt64LittleEndian(msg.Slice(4, 8)));
    }

    public static byte[] EncodeGmsStartGameReq() => [0x18];

    public static byte[] EncodeGmsStartVerify(int transactionId)
    {
        if (transactionId <= 0) throw new WireException("positive int32 transaction_id required");
        var buf = new byte[10];
        buf[0] = 0x70; buf[1] = 0x70;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(2, 4), 7);
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(6, 4), transactionId);
        return buf;
    }

    public static int DecodeGmsStartVerify(ReadOnlySpan<byte> msg)
    {
        if (msg.Length != 10 || msg[0] != 0x70 || msg[1] != 0x70)
            throw new WireException("not a 10-byte STARTGAME_VERIFY message");
        int kind = BinaryPrimitives.ReadInt32LittleEndian(msg.Slice(2, 4));
        int tid = BinaryPrimitives.ReadInt32LittleEndian(msg.Slice(6, 4));
        if (kind != 7 || tid <= 0) throw new WireException("invalid STARTGAME_VERIFY kind or transaction_id");
        return tid;
    }

    public static byte[] EncodeGmsConfirmStartReq(int transactionId)
    {
        if (transactionId <= 0) throw new WireException("positive int32 transaction_id required");
        var buf = new byte[5];
        buf[0] = 0x05;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(1, 4), transactionId);
        return buf;
    }

    public static int DecodeGmsConfirmStartReq(ReadOnlySpan<byte> body)
    {
        if (body.Length != 5 || body[0] != 0x05) throw new WireException("invalid CONFIRM_START_GAME request");
        int tid = BinaryPrimitives.ReadInt32LittleEndian(body.Slice(1, 4));
        if (tid <= 0) throw new WireException("CONFIRM_START_GAME transaction_id must be positive");
        return tid;
    }

    public static byte[] EncodeGmsStartResult(byte resultCode, ushort? queueSize = 0)
    {
        using var obj = new MemoryStream();
        obj.Write([0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, resultCode]);
        if (queueSize.HasValue)
        {
            obj.Write([0x01, 0x01, 0x00]);
            Span<byte> q = stackalloc byte[2];
            BinaryPrimitives.WriteUInt16LittleEndian(q, queueSize.Value);
            obj.Write(q);
            obj.WriteByte(0xFF);
        }
        var payload = obj.ToArray();
        var lenBytes = NativeTransport.EncodeVn2(payload.Length);
        var buf = new byte[2 + lenBytes.Length + payload.Length];
        buf[0] = 0x70; buf[1] = 0x05;
        lenBytes.CopyTo(buf, 2);
        payload.CopyTo(buf, 2 + lenBytes.Length);
        return buf;
    }

    public static GmsStartResult DecodeGmsStartResult(ReadOnlySpan<byte> msg)
    {
        if (msg.Length < 4 || msg[0] != 0x70 || msg[1] != 0x05)
            throw new WireException("not a 0x70 0x05 START_GAME result");
        var (size, pos) = NativeTransport.DecodeVn2(msg, 2);
        if (pos + size != msg.Length || size < 9) throw new WireException("invalid START_GAME result boundary");
        var obj = msg.Slice(pos, size);
        byte code = obj[8];
        ushort? q = obj.Length >= 15 && obj[9] == 1 && obj[10] == 1 && obj[11] == 0
            ? BinaryPrimitives.ReadUInt16LittleEndian(obj.Slice(12, 2))
            : null;
        return new GmsStartResult(code, q);
    }

    public static byte[] EncodeGmsEndGameReply(bool ok) => [0x70, 0x06, (byte)(ok ? 1 : 0)];

    public static bool DecodeGmsEndGameReply(ReadOnlySpan<byte> msg)
    {
        if (msg.Length != 3 || msg[0] != 0x70 || msg[1] != 0x06 || msg[2] > 1)
            throw new WireException("invalid 0x70 0x06 ENDGAME reply");
        return msg[2] == 1;
    }

    public static byte[] EncodeWorldMove(float x, float y, float z, ulong areaId)
    {
        if (areaId == 0) throw new WireException("area_id must be positive");
        var buf = new byte[28];
        buf[0] = 0x4A; buf[1] = 4;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), 1);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(8, 4), x);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(12, 4), y);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(16, 4), z);
        BinaryPrimitives.WriteUInt64LittleEndian(buf.AsSpan(20, 8), areaId);
        return buf;
    }

    public static byte[] EncodeWorldStop()
    {
        var buf = new byte[28];
        buf[0] = 0x4A;
        return buf;
    }

    public static WorldTaskCommand DecodeWorldTask(ReadOnlySpan<byte> body)
    {
        if (body.Length != 28 || body[0] != 0x4A)
            throw new WireException("expected 28-byte 0x4A world task command");
        return new WorldTaskCommand(
            body[1],
            BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2)),
            BinaryPrimitives.ReadSingleLittleEndian(body.Slice(8, 4)),
            BinaryPrimitives.ReadSingleLittleEndian(body.Slice(12, 4)),
            BinaryPrimitives.ReadSingleLittleEndian(body.Slice(16, 4)),
            BinaryPrimitives.ReadUInt64LittleEndian(body.Slice(20, 8)), body[4] != 0);
    }

    public static WorldSkillTaskCommand DecodeWorldSkillTask(ReadOnlySpan<byte> body)
    {
        if (body.Length != 52 || body[0] != 0x4A || body[1] != 0x02)
            throw new WireException("expected 52-byte world skill task command");
        ushort skill = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        ushort target = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(4, 2));
        float ax = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(8, 4));
        float ay = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(12, 4));
        float az = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(16, 4));
        ulong anav = BinaryPrimitives.ReadUInt64LittleEndian(body.Slice(20, 8));
        float x = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(28, 4));
        float y = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(32, 4));
        float z = BinaryPrimitives.ReadSingleLittleEndian(body.Slice(36, 4));
        ulong areaId = BinaryPrimitives.ReadUInt64LittleEndian(body.Slice(40, 8));
        uint tick = BinaryPrimitives.ReadUInt32LittleEndian(body.Slice(48, 4));
        if (!float.IsFinite(x) || !float.IsFinite(y) || !float.IsFinite(z))
            throw new WireException("nonfinite world skill task position");
        return new WorldSkillTaskCommand(skill, target, (x, y, z), areaId, (ax, ay, az), anav, tick);
    }

    public static byte[] EncodeWorldReturnToSelection(int ping = 0)
    {
        var buf = new byte[6];
        buf[0] = 0x2C; buf[1] = 0x01;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(2, 4), ping);
        return buf;
    }

    public static int DecodeWorldReturnToSelection(ReadOnlySpan<byte> body)
    {
        if (body.Length != 6 || body[0] != 0x2C || body[1] != 0x01)
            throw new WireException("expected 6-byte 0x2C 0x01 return command");
        return BinaryPrimitives.ReadInt32LittleEndian(body.Slice(2, 4));
    }

    public static byte[] EncodePrivateChatReq(string target, string text)
    {
        var targetRaw = Gb18030.GetBytes(target);
        var textRaw = Gb18030.GetBytes(text);
        if (targetRaw.Length is 0 or > 255 || textRaw.Length is 0 or > 65535)
            throw new WireException("private chat target/text empty or out of bounds");
        var buf = new byte[5 + targetRaw.Length + textRaw.Length];
        buf[0] = 0x01; buf[1] = 0x01;
        buf[2] = (byte)targetRaw.Length;
        targetRaw.CopyTo(buf, 3);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3 + targetRaw.Length, 2), (ushort)textRaw.Length);
        textRaw.CopyTo(buf, 5 + targetRaw.Length);
        return buf;
    }

    public static PrivateChatMessage DecodePrivateChatReq(ReadOnlySpan<byte> body)
    {
        if (body.Length < 6 || body[0] != 0x01 || body[1] != 0x01)
            throw new WireException("not a 0x01 0x01 private chat request");
        int targetLen = body[2];
        if (3 + targetLen + 2 > body.Length) throw new WireException("truncated private chat target");
        string target = Gb18030.GetString(body.Slice(3, targetLen));
        int textLen = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(3 + targetLen, 2));
        int textStart = 5 + targetLen;
        if (textStart + textLen != body.Length) throw new WireException("private chat text boundary mismatch");
        string text = Gb18030.GetString(body.Slice(textStart, textLen));
        return new PrivateChatMessage(target, text);
    }

    public static byte[] EncodePrivateChatDelivery(string sender, string text, int vip = 0)
    {
        var senderRaw = Gb18030.GetBytes(sender);
        var textRaw = Gb18030.GetBytes(text);
        if (senderRaw.Length is 0 or > 255 || textRaw.Length is 0 or > 65535)
            throw new WireException("private chat sender/text empty or out of bounds");
        var buf = new byte[11 + senderRaw.Length + textRaw.Length];
        buf[0] = 0xC9; buf[1] = 0x02; buf[2] = 0x01;
        buf[3] = (byte)senderRaw.Length;
        senderRaw.CopyTo(buf, 4);
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(4 + senderRaw.Length, 4), vip);
        buf[8 + senderRaw.Length] = 0;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(9 + senderRaw.Length, 2), (ushort)textRaw.Length);
        textRaw.CopyTo(buf, 11 + senderRaw.Length);
        return buf;
    }

    public static PrivateChatDelivery DecodePrivateChatDelivery(ReadOnlySpan<byte> msg)
    {
        if (msg.Length < 11 || msg[0] != 0xC9 || msg[1] != 0x02 || msg[2] != 0x01)
            throw new WireException("not a 0xC9 0x02 0x01 private chat delivery");
        int senderLen = msg[3];
        if (4 + senderLen + 7 > msg.Length) throw new WireException("truncated private chat sender");
        string sender = Gb18030.GetString(msg.Slice(4, senderLen));
        int vip = BinaryPrimitives.ReadInt32LittleEndian(msg.Slice(4 + senderLen, 4));
        if (msg[8 + senderLen] != 0) throw new WireException("unexpected private chat VIP padding byte");
        int textLen = BinaryPrimitives.ReadUInt16LittleEndian(msg.Slice(9 + senderLen, 2));
        int textStart = 11 + senderLen;
        if (textStart + textLen != msg.Length) throw new WireException("private chat delivery boundary mismatch");
        string text = Gb18030.GetString(msg.Slice(textStart, textLen));
        return new PrivateChatDelivery(sender, text, vip);
    }

    [GeneratedRegex(@"^[A-Za-z0-9_-]{2,18}$")]
    private static partial Regex AccountNameRegex();
}
