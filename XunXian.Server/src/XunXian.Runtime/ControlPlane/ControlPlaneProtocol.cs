using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Server;
using XunXian.Persistence;

namespace XunXian.Runtime.ControlPlane;

public sealed class ControlPlaneProtocolException(string message) : InvalidOperationException(message);

public sealed record CaafsAllocFrame(byte Cmd, uint CorrId, uint Ip, uint RoutePassword, byte NetworkType);

public sealed record GmsWantClsFrame(byte Cmd, int ClientId, uint RoutePassword);

public sealed record ClsAcceptedExt(int ClientId, uint RoutePassword);

public sealed record ClsPlayerAcceptedFrame(byte Cmd, byte Result, int ClientId);

public sealed record ClsRoutedAppPacket(
    byte AppChannel,
    byte ForwardCmd,
    byte RouteIndex,
    string TargetKind,
    int? GzsIndex,
    byte[] Payload);

public static class ControlPlaneCodec
{
    public const byte CaafsAllocCmd = 0x03;
    public const byte GmsWantClsCmd = 0x22;
    public const byte ClsPlayerAcceptedCmd = 0x19;
    public const byte GmsRouteIndex = 0x1e;
    public const byte CurrentGzsRouteIndex = 0xff;
    public const byte MaxExplicitGzsIndex = 0x33;

    public const byte LoginOpcode = 3;
    public const byte SelectCharOpcode = 4;
    public const byte EnterLineOpcode = 5;
    public const byte ReturnCharSelectOpcode = 6;
    public const byte LogoutOpcode = 7;

    public static byte[] EncodeCaafsAlloc(uint corrId, uint ip = 0, uint routePassword = 0, byte networkType = 0)
    {
        var buf = new byte[14];
        buf[0] = CaafsAllocCmd;
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(1, 4), corrId);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(5, 4), ip);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(9, 4), routePassword);
        buf[13] = networkType;
        return buf;
    }

    public static CaafsAllocFrame DecodeCaafsAlloc(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 14 || raw[0] != CaafsAllocCmd)
            throw new ControlPlaneProtocolException("invalid CAAFS ALLOC frame (expected 14 bytes starting with 0x03)");
        return new CaafsAllocFrame(
            raw[0],
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(1, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(5, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(9, 4)),
            raw[13]);
    }

    public static byte[] EncodeGmsWantCls(int clientId, uint routePassword)
    {
        var buf = new byte[9];
        buf[0] = GmsWantClsCmd;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(1, 4), clientId);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(5, 4), routePassword);
        return buf;
    }

    public static GmsWantClsFrame DecodeGmsWantCls(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 9 || raw[0] != GmsWantClsCmd)
            throw new ControlPlaneProtocolException("invalid GMS_CLS_CLIENTWANTCLS_T frame (expected 9 bytes starting with 0x22)");
        return new GmsWantClsFrame(
            raw[0],
            BinaryPrimitives.ReadInt32LittleEndian(raw.Slice(1, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(5, 4)));
    }

    public static byte[] EncodeClsAcceptedExt(int clientId, uint routePassword)
    {
        var buf = new byte[8];
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(0, 4), clientId);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(4, 4), routePassword);
        return buf;
    }

    public static ClsAcceptedExt DecodeClsAcceptedExt(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 8)
            throw new ControlPlaneProtocolException("ext info bad size (expected exactly 8 bytes)");
        return new ClsAcceptedExt(
            BinaryPrimitives.ReadInt32LittleEndian(raw.Slice(0, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(4, 4)));
    }

    public static byte[] EncodeClsPlayerAccepted(byte result, int clientId)
    {
        var buf = new byte[6];
        buf[0] = ClsPlayerAcceptedCmd;
        buf[1] = result;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(2, 4), clientId);
        return buf;
    }

    public static ClsPlayerAcceptedFrame DecodeClsPlayerAccepted(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 6 || raw[0] != ClsPlayerAcceptedCmd)
            throw new ControlPlaneProtocolException("invalid CLS Player accepted frame (expected 6 bytes starting with 0x19)");
        return new ClsPlayerAcceptedFrame(raw[0], raw[1], BinaryPrimitives.ReadInt32LittleEndian(raw.Slice(2, 4)));
    }

    public static ClsRoutedAppPacket RouteClsAppPacket(ReadOnlySpan<byte> raw, int? currentGzsIndex = null)
    {
        if (raw.Length < 2)
            throw new ControlPlaneProtocolException("app packet shorter than 2 routing bytes");
        byte channelByte = raw[0];
        byte routeIdx = raw[1];
        byte forwardCmd = channelByte switch
        {
            0x66 => 0xc9,
            0x67 => 0xca,
            _ => throw new ControlPlaneProtocolException($"unsupported XCLS2 app channel byte: 0x{channelByte:x2}")
        };

        string targetKind;
        int? resolvedGzs;
        if (routeIdx == GmsRouteIndex)
        {
            targetKind = "gms";
            resolvedGzs = null;
        }
        else if (routeIdx == CurrentGzsRouteIndex)
        {
            if (!currentGzsIndex.HasValue)
                throw new ControlPlaneProtocolException("0xff route requested without an active gzs_index");
            targetKind = "gzs";
            resolvedGzs = currentGzsIndex.Value;
        }
        else if (routeIdx <= MaxExplicitGzsIndex)
        {
            targetKind = "gzs";
            resolvedGzs = routeIdx;
        }
        else
        {
            throw new ControlPlaneProtocolException($"unsupported XCLS2 service route index: 0x{routeIdx:x2}");
        }

        return new ClsRoutedAppPacket(channelByte, forwardCmd, routeIdx, targetKind, resolvedGzs, raw[2..].ToArray());
    }

    public static byte[] BuildGmsCommandPacket(byte opcode, object body, byte channel = 0x66)
    {
        var jsonBytes = JsonSerializer.SerializeToUtf8Bytes(body);
        var buf = new byte[3 + jsonBytes.Length];
        buf[0] = channel;
        buf[1] = GmsRouteIndex;
        buf[2] = opcode;
        jsonBytes.CopyTo(buf, 3);
        return buf;
    }
}

public sealed class OfflineControlPlane : IDisposable
{
    public sealed class ClsRouteEntry
    {
        public int ClientId { get; init; }
        public uint RoutePassword { get; init; }
        public int State { get; set; }
        public int? GzsIndex { get; set; }
    }

    public sealed class GmsSession
    {
        public int ClientId { get; init; }
        public string State { get; set; } = "ONLINE_BOUND";
        public long? AccountId { get; set; }
        public long OwnerGeneration { get; set; }
        public string? SelectedOnlyId { get; set; }
        public int? GzsIndex { get; set; }
        public int? SceneId { get; set; }
    }

    private readonly string? saveDir;
    private readonly SqliteCharacterStore? database;
    private readonly CharacterWriteQueue? writeQueue;
    private readonly long clockOriginMs = Environment.TickCount64;
    private readonly long checkpointMs;
    private readonly Dictionary<int, ClsRouteEntry> clsRoutes = [];
    private readonly Dictionary<int, GmsSession> gmsSessions = [];
    private readonly Dictionary<long, long> accountOwners = [];
    private readonly Dictionary<string, byte[]> memorySaves = new(StringComparer.Ordinal);
    private readonly Dictionary<int, int> sceneToGzs = [];
    private uint nextCorrId = 100;
    private bool disposed;

    public string? SaveDir => saveDir;
    public bool UsesDatabase => database != null;
    public double GameTime => (database == null ? Environment.TickCount64 :
        checkpointMs + (Environment.TickCount64 - clockOriginMs)) / 1000d;
    public IReadOnlyDictionary<int, ClsRouteEntry> ClsRoutes => clsRoutes;
    public IReadOnlyDictionary<int, GmsSession> GmsSessions => gmsSessions;

    public void RegisterLineRoute(int gzsIndex, IEnumerable<int> sceneIds)
    {
        foreach (int sid in sceneIds) sceneToGzs[sid] = gzsIndex;
    }

    public int ResolveGzsForScene(int sceneId, int fallbackGzs = 1) =>
        sceneToGzs.TryGetValue(sceneId, out int gzs) ? gzs : fallbackGzs;

    public OfflineControlPlane(string? saveDir = null, SqliteCharacterStore? database = null)
    {
        if (saveDir != null && database != null) throw new ArgumentException("choose one character storage");
        this.saveDir = saveDir;
        this.database = database;
        checkpointMs = database?.GameTick() ?? 0;
        if (database != null) writeQueue = new CharacterWriteQueue(database);
        if (this.saveDir != null)
        {
            Directory.CreateDirectory(this.saveDir);
        }
    }

    public CaafsAllocFrame AllocateCaafs(uint ip = 0, uint routePassword = 0, byte networkType = 0)
    {
        var frame = ControlPlaneCodec.EncodeCaafsAlloc(nextCorrId++, ip, routePassword, networkType);
        return ControlPlaneCodec.DecodeCaafsAlloc(frame);
    }

    public ClsRouteEntry GmsWantCls(int clientId, uint routePassword, int? gzsIndex = null)
    {
        var entry = new ClsRouteEntry
        {
            ClientId = clientId,
            RoutePassword = routePassword,
            State = 1,
            GzsIndex = gzsIndex,
        };
        clsRoutes[clientId] = entry;
        return entry;
    }

    public (bool Accepted, int CloseReason, string? Reason, byte[]? GmsNotify) ClsAcceptSlot(ReadOnlySpan<byte> extBytes)
    {
        if (extBytes.Length != 8) return (false, 2, "ext_info_bad_size", null);
        var parsed = ControlPlaneCodec.DecodeClsAcceptedExt(extBytes);
        if (!clsRoutes.TryGetValue(parsed.ClientId, out var route))
            return (false, 3, "clientid_not_exist", null);
        if (route.State != 1)
            return (false, 4, "route_state_invalid", null);
        if (route.RoutePassword != parsed.RoutePassword)
            return (false, 2, "route_password_mismatch", null);

        route.State = 2;
        gmsSessions[parsed.ClientId] = new GmsSession
        {
            ClientId = parsed.ClientId,
            State = "ONLINE_BOUND",
            GzsIndex = route.GzsIndex,
        };
        return (true, 0, null, ControlPlaneCodec.EncodeClsPlayerAccepted(0, parsed.ClientId));
    }

    public string WriteSave(string onlyId, byte[] blob)
    {
        if (database != null)
        {
            ulong id = ulong.Parse(onlyId);
            writeQueue?.WaitForIdle(id);
            var snapshot = database.Read(id);
            ulong account = SaveDocument.Parse(blob).Scalar(5) is ulong owner ? owner
                : throw new InvalidDataException("missing save owner");
            database.Commit(new(id, account, snapshot?.Revision ?? 0, Guid.NewGuid(), blob, GameTick: TimeTick()));
            return Convert.ToHexStringLower(SHA256.HashData(blob));
        }
        if (saveDir != null)
        {
            var target = Path.Combine(saveDir, $"{onlyId}.v11.bin");
            var tmp = Path.Combine(saveDir, $"{onlyId}.tmp");
            File.WriteAllBytes(tmp, blob);
            File.Move(tmp, target, overwrite: true);
        }
        memorySaves[onlyId] = blob;
        return Convert.ToHexStringLower(SHA256.HashData(blob));
    }

    internal ulong[]? OwnedCharacters(ulong account) => database?.Characters(account);

    internal IEnumerable<string> CharacterKeys() => database != null ? database.Characters().Select(id => id.ToString()) :
        saveDir == null ? memorySaves.Keys :
        Directory.EnumerateFiles(saveDir, "*.v11.bin").Select(path => Path.GetFileName(path)[..^8]);

    public byte[]? ReadSave(string onlyId)
    {
        if (database != null)
        {
            if (!ulong.TryParse(onlyId, out var id)) return null;
            writeQueue?.WaitForIdle(id);
            return database.ExportV11(id);
        }
        if (saveDir != null)
        {
            var target = Path.Combine(saveDir, $"{onlyId}.v11.bin");
            if (File.Exists(target)) return File.ReadAllBytes(target);
        }
        return memorySaves.GetValueOrDefault(onlyId);
    }

    public byte[]? ExportV11(ulong id)
    {
        if (database == null) return ReadSave(id.ToString());
        writeQueue?.WaitForIdle(id);
        return database.ExportV11(id);
    }

    public bool MatchesSnapshot(CharacterSnapshot expected, byte[] candidateV11) =>
        database != null ? SqliteCharacterStore.MatchesV11(expected, candidateV11) : expected.Save.SequenceEqual(candidateV11);

    public byte[] Materialize(CharacterSnapshot snapshot) =>
        database != null ? SqliteCharacterStore.MaterializeV11(snapshot) : snapshot.Save;

    public CharacterSnapshot? ReadCharacter(ulong account, ulong id)
    {
        if (database != null)
        {
            writeQueue?.WaitForIdle(id);
            return database.Read(id) is { } snapshot && snapshot.Account == account ? snapshot : null;
        }
        var blob = new OfflineCharacters(this).Read(account, id);
        return blob == null ? null : new(id, account, 0, blob);
    }

    public void CreateCharacter(ulong account, ulong id, byte[] blob)
    {
        if (database != null)
        {
            writeQueue?.WaitForIdle(id);
            database.Commit(new(id, account, 0, Guid.NewGuid(), blob, GameTick: TimeTick()));
        }
        else WriteSave(id.ToString(), blob);
    }

    public void UpdateCharacter(CharacterSnapshot expected, byte[] blob, CharacterResidence? residence = null,
        CharacterTiming? timing = null, CharacterQuests? quests = null, CharacterInventory? inventory = null,
        CharacterProfile? profile = null, CharacterSkills? skills = null)
    {
        if (database != null)
        {
            writeQueue?.WaitForIdle(expected.Id);
            long tick = Math.Max(TimeTick(), expected.GameTick);
            database.Commit(new(expected.Id, expected.Account, expected.Revision, Guid.NewGuid(), blob, residence, tick,
                timing, quests, inventory, profile, skills));
        }
        else
        {
            var current = ReadSave(expected.Id.ToString());
            if (current == null || !current.SequenceEqual(expected.Save))
                throw new CharacterConflictException("character file changed before write");
            WriteSave(expected.Id.ToString(), blob);
        }
    }

    private long TimeTick() => (long)(GameTime * 1000);
    public void CheckpointTime() => database?.Checkpoint(TimeTick());

    public void EnqueueCheckpoint(ulong account, ulong id, int scene, int line, float x, float y, float z,
        CharacterTiming? timing, long? gameTick = null, SavedQuestUnit[]? activeQuests = null,
        CombatVitalsCheckpoint? vitals = null)
    {
        long tick = gameTick is long requested ? Math.Max(requested, TimeTick()) : TimeTick();
        writeQueue?.Enqueue(new(id, account, scene, line, x, y, z, timing, tick, activeQuests) { Vitals = vitals });
    }

    public void EnqueueClock(long? gameTick = null)
    {
        writeQueue?.EnqueueClock(gameTick ?? TimeTick());
    }

    public void InvalidateCheckpoint(ulong id) => writeQueue?.Invalidate(id);

    public ulong[] DrainFailedCheckpoints() => writeQueue?.DrainFailed() ?? [];

    public void FlushPersistence() => writeQueue?.Flush();

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        writeQueue?.Dispose();
        database?.Dispose();
    }

    public string DispatchGms(int clientId, ReadOnlySpan<byte> appPacket, long ownerGeneration = 1)
    {
        if (!clsRoutes.TryGetValue(clientId, out var route) || route.State != 2)
            throw new ControlPlaneProtocolException($"client {clientId} has not completed CLS ACCEPTED");

        var routed = ControlPlaneCodec.RouteClsAppPacket(appPacket, route.GzsIndex);
        if (routed.TargetKind != "gms")
        {
            return $"gzs:{routed.GzsIndex}";
        }
        if (routed.Payload.Length == 0)
            throw new ControlPlaneProtocolException("empty GMS payload");

        byte opcode = routed.Payload[0];
        using var doc = routed.Payload.Length > 1
            ? JsonDocument.Parse(routed.Payload.AsMemory(1))
            : JsonDocument.Parse("{}");
        var body = doc.RootElement;
        var session = gmsSessions[clientId];

        if (opcode == ControlPlaneCodec.LoginOpcode)
        {
            long accountId = body.GetProperty("account_id").GetInt64();
            CheckOwnerFence(session, accountId, ownerGeneration);
            session.AccountId = accountId;
            session.State = "LOGGED_IN";
            return session.State;
        }

        if (!session.AccountId.HasValue)
            throw new ControlPlaneProtocolException("client must LOGIN before other GMS commands");
        CheckOwnerFence(session, session.AccountId.Value, ownerGeneration);

        switch (opcode)
        {
            case ControlPlaneCodec.SelectCharOpcode:
                session.SelectedOnlyId = body.GetProperty("only_id").GetInt64().ToString();
                session.State = "CHAR_SELECTED";
                return session.State;
            case ControlPlaneCodec.EnterLineOpcode:
                if (string.IsNullOrEmpty(session.SelectedOnlyId))
                    throw new ControlPlaneProtocolException("select_char required before enter_line");
                int gzsIdx = body.GetProperty("gzs_index").GetInt32();
                int scnId = body.GetProperty("scene_id").GetInt32();
                route.GzsIndex = gzsIdx;
                session.GzsIndex = gzsIdx;
                session.SceneId = scnId;
                session.State = "IN_WORLD";
                return session.State;
            case ControlPlaneCodec.ReturnCharSelectOpcode:
            case ControlPlaneCodec.LogoutOpcode:
                if (string.IsNullOrEmpty(session.SelectedOnlyId))
                    throw new ControlPlaneProtocolException("no active character to save");
                session.SceneId = null;
                session.State = opcode == ControlPlaneCodec.LogoutOpcode ? "LOGGED_OUT" : "CHAR_SELECT";
                return session.State;
            default:
                throw new ControlPlaneProtocolException($"unsupported GMS opcode: {opcode}");
        }
    }

    private void CheckOwnerFence(GmsSession session, long accountId, long ownerGeneration)
    {
        if (accountOwners.TryGetValue(accountId, out long currentOwner) &&
            (ownerGeneration < currentOwner ||
             (ownerGeneration == currentOwner && session.OwnerGeneration != ownerGeneration)))
        {
            throw new ControlPlaneProtocolException(
                $"fenced: account {accountId} owned by generation {currentOwner}, got {ownerGeneration}");
        }
        if (ownerGeneration < session.OwnerGeneration)
        {
            throw new ControlPlaneProtocolException(
                $"fenced: stale owner_generation {ownerGeneration} < {session.OwnerGeneration}");
        }
        accountOwners[accountId] = Math.Max(currentOwner, ownerGeneration);
        session.OwnerGeneration = ownerGeneration;
    }
}
