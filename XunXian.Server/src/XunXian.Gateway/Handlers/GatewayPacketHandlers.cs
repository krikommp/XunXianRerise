using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed record OutboundDelivery(GatewayPeerSession Target, int Channel, byte[] Payload);

public sealed class GatewayPacketHandlers
{
    private readonly LobbyPacketHandler lobby;
    private readonly WorldMovementHandler movement;

    public LobbyPacketHandler Lobby => lobby;
    public CombatPacketHandler Combat { get; }
    public InventoryQuestHandler InventoryQuest { get; }
    public SocialPacketHandler Social { get; }

    public GatewayPacketHandlers(
        OfflineControlPlane controlPlane,
        SceneSightSync? sightSync = null,
        SavedScene? scene = null,
        Func<ushort, byte, SavedScene?>? sceneResolver = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        FieldCombatEngine? fieldEngine = null,
        ItemUseRuntime? itemUseRuntime = null)
    {
        Combat = new CombatPacketHandler(fieldEngine, controlPlane);
        movement = new WorldMovementHandler(sightSync ?? new SceneSightSync(), Combat);
        lobby = new LobbyPacketHandler(controlPlane, Combat, scene, movement, sceneResolver, clientSyncAttributeIds, tableRowLookup);
        InventoryQuest = new InventoryQuestHandler(controlPlane, tableRowLookup, itemUseRuntime);
        Social = new SocialPacketHandler();
    }

    public IReadOnlyList<OutboundDelivery> Tick(IReadOnlyCollection<GatewayPeerSession> peers, double now, double sight)
    {
        var deliveries = new List<OutboundDelivery>();
        movement.Advance(peers, now, sight, deliveries);
        var approaches = peers.Where(p => p.InWorld && p.SkillApproach != null).ToArray();
        deliveries.AddRange(Combat.TickWorldCombat(peers, now, sight));
        foreach (var peer in approaches) movement.SyncSightForMove(peer, peers, sight, deliveries);
        return deliveries;
    }

    public IReadOnlyList<OutboundDelivery> DispatchChannel(
        GatewayPeerSession session,
        int channel,
        ReadOnlySpan<byte> message,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius = 60.0)
    {
        if (session.InWorld && channel == 1 && message.Length >= 2 && message[0] == 0x01 && message[1] == 0x01)
        {
            return Social.HandlePrivateChat(session, message, allPeers);
        }

        if (channel == 0 && message.Length >= 3 &&
            (message[0] == NativeAppCodecs.RouteChannelNormal || message[0] == NativeAppCodecs.RouteChannelHigh))
        {
            var (_, routeIdx, body) = NativeAppCodecs.UnwrapClientRoute(message);
            if (routeIdx == NativeAppCodecs.RouteGms)
            {
                return lobby.HandleGmsMessage(session, body, allPeers, sightRadius);
            }
            if (routeIdx != NativeAppCodecs.RouteCurrentGzs && routeIdx != session.GzsIndex) return [];
            return HandleWorldMessage(session, body, allPeers, sightRadius);
        }

        return [];
    }

    private IReadOnlyList<OutboundDelivery> HandleWorldMessage(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        if (!session.InWorld || body.IsEmpty) return [];

        if (body.Length == 3 && body[0] == 0x49)
        {
            return Combat.HandleTargetSelection(session, body, allPeers, sightRadius);
        }

        if (body.Length == 2 && body[0] == 0x47 && body[1] <= 6)
        {
            return movement.HandleMoveMethod(session, body[1], allPeers, sightRadius);
        }

        if (body[0] == 0x4A && body.Length == 52 && body[1] == 0x02)
        {
            return Combat.HandleSkillCast(session, body, allPeers, sightRadius);
        }

        if (body[0] == 0x4A && body.Length == 28 && body[1] == 0x07)
        {
            return Combat.HandleLootInteract(session, body);
        }

        if (body[0] == 0x4A && body.Length == 28)
        {
            var moved = movement.HandleMove(session, body, allPeers, sightRadius).ToList();
            Combat.SyncNpcSight(session, sightRadius, moved);
            return moved;
        }

        if (body[0] == 0x29 && body.Length == 9 && body[1] == 0x0E)
        {
            return Combat.HandleLootTakeAll(session);
        }

        if (body[0] == 0x29 && body.Length == 9 && body[1] == 0x1B)
        {
            var revived = Combat.HandleReviveAtPortal(session).ToList();
            if (revived.Count == 0) return [];
            movement.SyncSightForMove(session, allPeers, sightRadius, revived);
            Combat.SyncNpcSight(session, sightRadius, revived);
            foreach (var viewer in allPeers.Where(p => p != session && p.InWorld && p.SharesScene(session) &&
                Vec3F.DistanceXZ(p.Position, session.Position) <= sightRadius))
            {
                revived.Add(new(viewer, 0, GatewayWorldEntry.EncodeRevivalMove((ushort)session.AutoId,
                    session.Position.X, session.Position.Y, session.Position.Z, session.AreaId)));
                revived.Add(new(viewer, 0, GatewayWorldEntry.EncodeRevivalClear((ushort)session.AutoId)));
            }
            return revived;
        }

        if (body[0] == 0x29 && body.Length == 9 && body[1] == 0x23)
        {
            return Combat.HandleCancelState(session, body);
        }

        if (body[0] == 0x29 && body.Length == 9 && body[1] is 0x0A or 0x0B or 0x2C or 0x02 or 0x06)
        {
            return InventoryQuest.HandleNativeCommand(session, body, allPeers, sightRadius);
        }

        if (body.Length == 6 && body[0] == 0x2C && body[1] == 0x01)
        {
            return lobby.HandleReturnToSelection(session, body, allPeers);
        }

        return [];
    }
}
