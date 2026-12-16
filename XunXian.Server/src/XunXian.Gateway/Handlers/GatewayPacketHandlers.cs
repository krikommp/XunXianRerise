using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;
using XunXian.Protocol;

namespace XunXian.Gateway.Handlers;

public sealed record OutboundDelivery(GatewayPeerSession Target, int Channel, ServerMessage Message);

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
        var request = NativeAppCodecs.DecodeClientRequest(channel, message, session.GzsIndex, session.InWorld);
        return Dispatch(session, request, allPeers, sightRadius);
    }

    internal IReadOnlyList<OutboundDelivery> Dispatch(GatewayPeerSession session, IClientRequest? request,
        IReadOnlyCollection<GatewayPeerSession> allPeers, double sightRadius)
    {
        try
        {
            return request switch
            {
                ILobbyRequest lobbyRequest => lobby.HandleGmsMessage(session, lobbyRequest, allPeers, sightRadius),
                PrivateChatMessage chat => Social.HandlePrivateChat(session, chat, allPeers),
                SelectTarget target => Combat.HandleTargetSelection(session, target.TargetId, allPeers, sightRadius),
                ChangeMoveMethod move => movement.HandleMoveMethod(session, move.Method, allPeers, sightRadius),
                WorldSkillTaskCommand skill => Combat.HandleSkillCast(session, skill, allPeers, sightRadius),
                WorldTaskCommand task => Move(task),
                OpenLoot loot => Combat.HandleLootInteract(session, loot.TargetId),
                TakeAllLoot => Combat.HandleLootTakeAll(session),
                ReviveAtPortal => Revive(),
                CancelState cancel => Combat.HandleCancelState(session, cancel.Serial),
                MoveItem item => InventoryQuest.HandleMoveOrEquip(session, item.Source, item.Destination, allPeers, sightRadius),
                ToggleAvatar avatar => InventoryQuest.HandleAvatarToggle(session, avatar.FlagIndex, allPeers, sightRadius),
                UseItem item => InventoryQuest.HandleItemUse(session, item.Position),
                AcceptQuest quest => InventoryQuest.HandleQuestAccept(session, quest.QuestId),
                CompleteQuest quest => InventoryQuest.HandleQuestComplete(session, quest.QuestId),
                ReturnToSelection => lobby.HandleReturnToSelection(session, allPeers),
                _ => []
            };
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
        {
            Console.Error.WriteLine($"GATEWAY {request?.GetType().Name} failed for slot {session.PeerSlot}: {error.Message}");
            return request is UseItem item ? [new(session, 0, new InventoryUnlock(item.Position))] : [];
        }

        IReadOnlyList<OutboundDelivery> Move(WorldTaskCommand task)
        {
            var moved = movement.HandleMove(session, task, allPeers, sightRadius).ToList();
            Combat.SyncNpcSight(session, sightRadius, moved);
            return moved;
        }

        IReadOnlyList<OutboundDelivery> Revive()
        {
            var revived = Combat.HandleReviveAtPortal(session).ToList();
            if (revived.Count == 0) return [];
            movement.SyncSightForMove(session, allPeers, sightRadius, revived);
            Combat.SyncNpcSight(session, sightRadius, revived);
            foreach (var viewer in allPeers.Where(p => p != session && p.InWorld && p.SharesScene(session) &&
                Vec3F.DistanceXZ(p.Position, session.Position) <= sightRadius))
            {
                revived.Add(new(viewer, 0, new RevivalMove((ushort)session.AutoId,
                    session.Position.X, session.Position.Y, session.Position.Z, session.AreaId)));
                revived.Add(new(viewer, 0, new RevivalClear((ushort)session.AutoId)));
            }
            return revived;
        }
    }
}
