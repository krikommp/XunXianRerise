using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed record OutboundDelivery(GatewayPeerSession Target, int Channel, byte[] Payload);

public delegate IReadOnlyList<byte[]> GatewayPacketHandler(GatewayPeerSession session, ReadOnlySpan<byte> payload);

public sealed class GatewayPacketHandlers
{
    private static readonly bool TraceWorld = Environment.GetEnvironmentVariable("XUNXIAN_TRACE_WORLD") == "1";
    private readonly Dictionary<(byte Channel, byte Opcode), GatewayPacketHandler> handlers = [];
    private readonly LobbyPacketHandler lobby;
    private readonly WorldMovementHandler movement;

    public LobbyPacketHandler Lobby => lobby;
    public CombatPacketHandler Combat { get; }
    public InventoryQuestHandler InventoryQuest { get; }
    public SocialPacketHandler Social { get; }

    public GatewayPacketHandlers(
        OfflineControlPlane controlPlane,
        GatewayLineRouter lines,
        GatewaySightSync? sightSync = null,
        SavedScene? scene = null,
        SkillCatalog? skills = null,
        TrialCombatEngine? combatEngine = null,
        Func<ushort, byte, SavedScene?>? sceneResolver = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        FieldCombatEngine? fieldEngine = null,
        ItemUseRuntime? itemUseRuntime = null)
    {
        movement = new WorldMovementHandler(sightSync ?? new GatewaySightSync(), scene);
        Combat = new CombatPacketHandler(skills, combatEngine, fieldEngine, controlPlane);
        lobby = new LobbyPacketHandler(controlPlane, lines, scene, movement, sceneResolver, clientSyncAttributeIds, tableRowLookup, Combat);
        InventoryQuest = new InventoryQuestHandler(scene, controlPlane, tableRowLookup, itemUseRuntime);
        Social = new SocialPacketHandler();

        Register(0x70, 0x01, lobby.HandleLineListRequest);
        Register(0x70, 0x03, lobby.HandleCharacterPreviewRequest);
    }

    public void Register(byte channel, byte opcode, GatewayPacketHandler handler) =>
        handlers[(channel, opcode)] = handler;

    public IReadOnlyList<byte[]> Dispatch(GatewayPeerSession session, ReadOnlySpan<byte> message)
    {
        if (message.Length < 2) return [];
        var key = (message[0], message[1]);
        return handlers.TryGetValue(key, out var handler) ? handler(session, message[2..]) : [];
    }

    public IReadOnlyList<OutboundDelivery> DispatchChannel(
        GatewayPeerSession session,
        int channel,
        ReadOnlySpan<byte> message,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius = 60.0)
    {
        if (channel == 1 && message.Length >= 2 && message[0] == 0x01 && message[1] == 0x01)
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
            if (!TraceWorld || !session.OriginalClient || !session.InWorld || body.Length == 0 ||
                (body.Length == 8 && body[0] == 0x48 && body[1] == 0))
                return HandleWorldMessage(session, body, allPeers, sightRadius);

            bool expression = body.Length == 8 && body[0] == 0x48 && body[1] == 2;
            int detailLength = expression || body[0] is 0x29 or 0x47 or 0x49 or 0x4A ? Math.Min(body.Length, 52) : Math.Min(body.Length, 2);
            Console.WriteLine($"{DateTimeOffset.Now:O} WORLD IN peer={session.PeerSlot} route={routeIdx:X2} len={body.Length} data={Convert.ToHexString(body[..detailLength])}");
            var replies = HandleWorldMessage(session, body, allPeers, sightRadius);
            var codes = string.Join(',', replies.Select(reply => Convert.ToHexString(reply.Payload.AsSpan(0, Math.Min(3, reply.Payload.Length)))));
            Console.WriteLine($"{DateTimeOffset.Now:O} WORLD OUT peer={session.PeerSlot} count={replies.Count} codes={codes}");
            return replies;
        }

        var legacyReplies = Dispatch(session, message);
        return legacyReplies.Select(r => new OutboundDelivery(session, channel, r)).ToArray();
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
            return Combat.HandleLootTakeAll(session, allPeers);
        }

        if (body[0] == 0x29 && body.Length == 9 && body[1] == 0x1B)
        {
            return Combat.HandleReviveAtPortal(session);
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

    public void SyncSightForMove(
        GatewayPeerSession observer,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius,
        List<OutboundDelivery> deliveries) =>
        movement.SyncSightForMove(observer, allPeers, sightRadius, deliveries);

    public void RemoveFromSight(
        GatewayPeerSession leaving,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        List<OutboundDelivery> deliveries) =>
        movement.RemoveFromSight(leaving, allPeers, deliveries);

    public void PersistSessionSave(GatewayPeerSession session) =>
        lobby.PersistSessionSave(session);
}
