using System.Net;
using Server;
using XunXian.Gameplay.Skills;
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
    public OnlinePlayer Player { get; internal set; } = new();
    internal long WorldEpoch { get; set; }
    internal bool Replaced { get; set; }
    public bool InWorld => !Replaced && Player.InWorld && (WorldEpoch == 0 || WorldEpoch == Player.SessionEpoch);
    public ulong CharacterId { get => Player.CharacterId; set => Player.CharacterId = value; }
    public ulong AccountId { get => Player.AccountId; set => Player.AccountId = value; }
    public int GzsIndex { get => Player.GzsIndex; set => Player.GzsIndex = value; }
    public int SceneId => Player.SceneId;
    public int AutoId => Player.AutoId;
    public Vec3F Position => Player.Position;
    public ulong AreaId => Player.AreaId;
    public string CharacterName { get => Player.CharacterName; set => Player.CharacterName = value; }
    public int CombatHealth => Player.CombatHealth;
    public GroundMotion? Walk => Player.Walk;
    public IReadOnlySet<int> VisibleNpcs => Player.VisibleNpcs;
    public int PeerSlot { get; }
    public int ClientId { get; set; }
    public bool OriginalClient { get; set; }
    public IPEndPoint? RemoteEndPoint { get; set; }
    public PeerHandshakeState HandshakeState { get; set; } = PeerHandshakeState.AwaitHello;
    public byte[]? SharedKey { get; set; }
    public NativeQuickCrypt? RecvCrypt0 { get; set; }
    public NativeQuickCrypt? RecvCrypt1 { get; set; }
    public NativeQuickCrypt? SendCrypt0 { get; set; }
    public NativeQuickCrypt? SendCrypt1 { get; set; }
    public bool LoggedIn { get; set; }
    public ulong? SelectedCharacterId { get; set; }
    public byte? SelectedLineIndex { get; set; }
    public byte? RoutedLine { get; init; }

    public SafeReceiver Channel0 { get; }
    public SafeReceiver Channel1 { get; }
    public PlainReceiver Channel2 { get; }
    public PlainReceiver Channel3 { get; }
    public SafeSender SendChannel0 { get; }
    public SafeSender SendChannel1 { get; }

    public long LastActivityMs { get; set; }
    public int RttMs { get; set; } = 20;
    public int PendingStartTransactionId { get; set; }

    internal void ClearWorldSelection()
    {
        WorldEpoch = 0;
        SelectedCharacterId = null;
        SelectedLineIndex = null;
        PendingStartTransactionId = 0;
    }

    public GatewayPeerSession(int peerSlot)
    {
        OriginalClient = false;
        PeerSlot = peerSlot;
        Channel0 = new SafeReceiver(0, peerSlot);
        Channel1 = new SafeReceiver(1, peerSlot);
        Channel2 = new PlainReceiver(2, peerSlot);
        Channel3 = new PlainReceiver(3, peerSlot);
        SendChannel0 = new SafeSender(0, 0);
        SendChannel1 = new SafeSender(0, 1);
    }
}
