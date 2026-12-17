using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayServer(OnlineGame game)
{
    public GatewayPacketHandlers Handlers { get; } = new(game);
    public Dictionary<int, GatewayPeerSession> Sessions { get; } = [];

    public void DisconnectSession(int peerSlot) => Sessions.Remove(peerSlot);
}
