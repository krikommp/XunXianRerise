using System.Net;
using System.Numerics;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Session;

public enum PeerHandshakeState
{
    AwaitHello = 0,
    AwaitProof = 1,
    Established = 2,
    Closed = 3,
}

public sealed class GatewayPeerSession
{
    public int PeerSlot { get; }
    public int ClientId { get; set; }
    public ulong AccountId { get; set; }
    public string AccountName { get; set; } = "";
    public ulong CharacterId { get; set; }
    public string CharacterName { get; set; } = "";
    public int SceneId { get; set; }
    public int GzsIndex { get; set; }
    public Vec3F Position { get; set; }
    public ulong AreaId { get; set; } = 1;
    internal SceneNavigation? Navigation { get; set; }
    internal byte MoveMethod { get; set; } = 1;
    internal ushort Yaw { get; set; }
    internal bool InFight { get; set; }
    internal int? RecoverySecond { get; set; }
    internal HashSet<int> VisibleNpcs { get; } = [];
    internal RageClock RageClock { get; set; } = new();
    internal CombatPacketHandler.OnlineCast? OnlineCast { get; set; }
    internal CombatPacketHandler.SkillApproach? SkillApproach { get; set; }
    internal List<CombatPacketHandler.ProjectileImpact> SkillProjectiles { get; } = [];
    internal Dictionary<ushort, CombatPacketHandler.PeriodicRage> SkillRageStates { get; } = [];
    public int AutoId { get; set; }
    public bool OriginalClient { get; set; }
    public bool InWorld { get; set; }
    public (int Model, int Level, int Career) Appearance { get; set; } = (GatewayLobby.FixtureModel, GatewayLobby.FixtureLevel, GatewayLobby.FixtureCareer);
    public ushort[] VisibleEquipment { get; set; } = new ushort[8];

    public IPEndPoint? RemoteEndPoint { get; set; }
    public PeerHandshakeState HandshakeState { get; set; } = PeerHandshakeState.AwaitHello;
    public BigInteger ServerDhPrivate { get; set; }
    public byte[]? SharedKey { get; set; }
    public NativeQuickCrypt? RecvCrypt0 { get; set; }
    public NativeQuickCrypt? RecvCrypt1 { get; set; }
    public NativeQuickCrypt? SendCrypt0 { get; set; }
    public NativeQuickCrypt? SendCrypt1 { get; set; }
    public NativeQuickCrypt? RecvCrypt
    {
        get => RecvCrypt0;
        set => RecvCrypt0 = value;
    }
    public NativeQuickCrypt? SendCrypt
    {
        get => SendCrypt0;
        set => SendCrypt0 = value;
    }

    public bool LoggedIn { get; set; }
    public ulong? SelectedCharacterId { get; set; }
    public byte? SelectedLineIndex { get; set; }
    public SavedScene? ActiveScene { get; set; }

    public SafeReceiver Channel0 { get; }
    public SafeReceiver Channel1 { get; }
    public PlainReceiver Channel2 { get; }
    public PlainReceiver Channel3 { get; }
    public SafeSender SendChannel0 { get; }
    public SafeSender SendChannel1 { get; }

    public long LastActivityMs { get; set; }
    public int RttMs { get; set; } = 20;
    public int PendingStartTransactionId { get; set; }
    public SceneMember? SceneMember { get; set; }
    public ulong NextOperationId { get; set; } = 1;
    public int CombatHealth { get; set; } = 1000;
    public int MaxHealth { get; set; } = 1000;
    public int CombatMana { get; set; } = 500;
    public int MaxMana { get; set; } = 500;
    public int Stamina { get; set; } = 100;
    public int MaxStamina { get; set; } = 100;
    public ushort DeadAreaId { get; set; }
    public long LastCombatMs { get; set; }
    public long LastRecoveryMs { get; set; }
    public ushort OpenLootTargetId { get; set; }
    public bool HasCombatSaveUpdates { get; set; }
    public Dictionary<ushort, (ushort Group, double ExpiresAt)> ActiveStates { get; } = [];
    public ushort NextStateSerial { get; set; } = 1;

    public GatewayPeerSession(int peerSlot)
    {
        PeerSlot = peerSlot;
        Channel0 = new SafeReceiver(0, peerSlot);
        Channel1 = new SafeReceiver(1, peerSlot);
        Channel2 = new PlainReceiver(2, peerSlot);
        Channel3 = new PlainReceiver(3, peerSlot);
        SendChannel0 = new SafeSender(0, 0);
        SendChannel1 = new SafeSender(0, 1);
    }
}
