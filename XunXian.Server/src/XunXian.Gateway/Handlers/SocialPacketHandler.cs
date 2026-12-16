using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Handlers;

public sealed class SocialPacketHandler
{
    public IReadOnlyList<OutboundDelivery> HandlePrivateChat(
        GatewayPeerSession session,
        PrivateChatMessage req,
        IReadOnlyCollection<GatewayPeerSession> allPeers)
    {
        var target = allPeers.FirstOrDefault(p =>
            p.InWorld && p.HandshakeState == PeerHandshakeState.Established &&
            string.Equals(p.CharacterName, req.PeerName, StringComparison.Ordinal));
        if (target == null) return [];

        var packet = NativeAppCodecs.EncodePrivateChatDelivery(session.CharacterName, req.Text, vip: 0);
        return [new OutboundDelivery(target, 1, packet)];
    }
}
