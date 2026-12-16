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
    public OnlineGame Game { get; }

    public LobbyPacketHandler Lobby => lobby;
    public OnlineCombat Combat => Game.Combat;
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
        ItemUseRuntime? itemUseRuntime = null,
        Func<double>? now = null)
    {
        Game = new OnlineGame(controlPlane, sightSync, fieldEngine, sceneResolver ?? ((_, _) => scene), tableRowLookup, now);
        lobby = new LobbyPacketHandler(controlPlane, Game, clientSyncAttributeIds, tableRowLookup);
        InventoryQuest = new InventoryQuestHandler(controlPlane, tableRowLookup, itemUseRuntime);
        Social = new SocialPacketHandler();
    }

    public IReadOnlyList<OutboundDelivery> Tick(double now, double sight, GameplayRuntime? gameplay = null) =>
        Deliver(Game.Step(now, sight, gameplay));

    internal static OutboundDelivery[] Deliver(IEnumerable<WorldDelivery> deliveries) =>
        deliveries.Where(d => d.Target is GatewayPeerSession)
            .Select(d => new OutboundDelivery((GatewayPeerSession)d.Target, 0, d.Message)).ToArray();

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
                SelectTarget target => Deliver(Game.SelectTarget(session, target.TargetId, sightRadius)),
                ChangeMoveMethod move => Deliver(Game.ChangeMoveMethod(session, move.Method, sightRadius)),
                WorldSkillTaskCommand skill => Deliver(Game.Cast(session, new(skill.SkillId, skill.TargetId), sightRadius)),
                WorldTaskCommand task => Deliver(Game.Move(session, new(task.StartsMovement, task.StopsMovement,
                    new(task.X, task.Y, task.Z), task.AreaId, task.Predicted), sightRadius)),
                OpenLoot loot => Deliver(Game.OpenLoot(session, loot.TargetId)),
                TakeAllLoot => Deliver(Game.TakeLoot(session)),
                ReviveAtPortal => Deliver(Game.Revive(session, sightRadius)),
                CancelState cancel => Deliver(Game.CancelState(session, cancel.Serial)),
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

    }
}
