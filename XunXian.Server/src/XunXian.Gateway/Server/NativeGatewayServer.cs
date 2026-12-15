using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayServer
{
    public OfflineControlPlane ControlPlane { get; }
    public GatewayLineRouter LineRouter { get; }
    public GatewaySceneRegistry SceneRegistry { get; }
    public GatewayPacketHandlers Handlers { get; }
    public GatewaySightSync SightSync { get; } = new();
    public Dictionary<int, GatewayPeerSession> Sessions { get; } = [];

    public NativeGatewayServer(OfflineControlPlane? controlPlane = null)
    {
        ControlPlane = controlPlane ?? new OfflineControlPlane();
        LineRouter = new GatewayLineRouter();
        SceneRegistry = new GatewaySceneRegistry();
        Handlers = new GatewayPacketHandlers(ControlPlane, LineRouter, SightSync);
    }

    public GatewayPeerSession AdmitSession(int peerSlot, int clientId, ulong accountId, ulong characterId, string characterName)
    {
        var session = new GatewayPeerSession(peerSlot)
        {
            ClientId = clientId,
            AccountId = accountId,
            CharacterId = characterId,
            CharacterName = characterName,
        };
        Sessions[peerSlot] = session;
        return session;
    }

    public void DisconnectSession(int peerSlot)
    {
        if (Sessions.Remove(peerSlot, out var session))
        {
            SightSync.RemoveObserver(session.CharacterId);
        }
    }
}
