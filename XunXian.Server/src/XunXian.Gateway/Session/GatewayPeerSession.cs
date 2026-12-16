using System.Net;
using Server;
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

public sealed class GatewayPeerSession : OnlinePlayer
{
    public int PeerSlot { get; }
    public int ClientId { get; set; }
    internal CombatPacketHandler.OnlineCast? OnlineCast { get; set; }
    internal CombatPacketHandler.SkillApproach? SkillApproach { get; set; }
    internal List<CombatPacketHandler.ProjectileImpact> SkillProjectiles { get; } = [];
    internal Dictionary<ushort, CombatPacketHandler.PeriodicRage> SkillRageStates { get; } = [];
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

    public SafeReceiver Channel0 { get; }
    public SafeReceiver Channel1 { get; }
    public PlainReceiver Channel2 { get; }
    public PlainReceiver Channel3 { get; }
    public SafeSender SendChannel0 { get; }
    public SafeSender SendChannel1 { get; }

    public long LastActivityMs { get; set; }
    public int RttMs { get; set; } = 20;
    public int PendingStartTransactionId { get; set; }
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
