using XunXian.Gameplay.Skills;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Session;

public sealed class GatewayPeerSession
{
    public int PeerSlot { get; }
    public int ClientId { get; set; }
    public ulong AccountId { get; set; }
    public ulong CharacterId { get; set; }
    public string CharacterName { get; set; } = "";
    public int SceneId { get; set; }
    public int GzsIndex { get; set; }
    public Vec3F Position { get; set; }
    public int AutoId { get; set; }
    public bool OriginalClient { get; set; }
    public (int Model, int Level, int Career) Appearance { get; set; } = (GatewayLobby.FixtureModel, GatewayLobby.FixtureLevel, GatewayLobby.FixtureCareer);
    public SafeReceiver Channel0 { get; }
    public SafeReceiver Channel1 { get; }

    public GatewayPeerSession(int peerSlot)
    {
        PeerSlot = peerSlot;
        Channel0 = new SafeReceiver(0, peerSlot);
        Channel1 = new SafeReceiver(1, peerSlot);
    }
}
