using XunXian.Gateway.Session;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Gateway.Handlers;

public delegate IReadOnlyList<byte[]> GatewayPacketHandler(GatewayPeerSession session, ReadOnlySpan<byte> payload);

public sealed class GatewayPacketHandlers
{
    private readonly Dictionary<(byte Channel, byte Opcode), GatewayPacketHandler> handlers = [];
    private readonly OfflineControlPlane controlPlane;
    private readonly GatewayLineRouter lines;

    public GatewayPacketHandlers(OfflineControlPlane controlPlane, GatewayLineRouter lines)
    {
        this.controlPlane = controlPlane;
        this.lines = lines;
        Register(0x70, 0x01, HandleLineListRequest);
        Register(0x70, 0x03, HandleCharacterPreviewRequest);
    }

    public void Register(byte channel, byte opcode, GatewayPacketHandler handler) =>
        handlers[(channel, opcode)] = handler;

    public IReadOnlyList<byte[]> Dispatch(GatewayPeerSession session, ReadOnlySpan<byte> message)
    {
        if (message.Length < 2) return [];
        var key = (message[0], message[1]);
        if (handlers.TryGetValue(key, out var handler))
        {
            return handler(session, message[2..]);
        }
        return [];
    }

    private IReadOnlyList<byte[]> HandleLineListRequest(GatewayPeerSession session, ReadOnlySpan<byte> payload) =>
        [GatewayLobby.CapturedLineList];

    private IReadOnlyList<byte[]> HandleCharacterPreviewRequest(GatewayPeerSession session, ReadOnlySpan<byte> payload)
    {
        var blob = GatewayLobby.FixturePlayerData(
            session.CharacterId,
            session.AccountId,
            session.CharacterName,
            session.SceneId,
            session.GzsIndex,
            (session.Position.X, session.Position.Y, session.Position.Z),
            session.Appearance);
        return [GatewayLobby.CharacterPreview(session.CharacterId, blob)];
    }
}
