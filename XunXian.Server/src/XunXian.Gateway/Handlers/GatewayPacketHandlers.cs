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
        Game = new OnlineGame(controlPlane, sightSync, fieldEngine, sceneResolver ?? ((_, _) => scene), tableRowLookup,
            now, itemUse: itemUseRuntime);
        lobby = new LobbyPacketHandler(controlPlane, Game, clientSyncAttributeIds, tableRowLookup);
        Social = new SocialPacketHandler();
    }

    public IReadOnlyList<OutboundDelivery> Tick(IReadOnlyCollection<GatewayPeerSession> peers, double now, double sight,
        GameplayRuntime? gameplay = null) => Deliver(Game.Step(now, sight, gameplay), peers);

    internal static OutboundDelivery[] Deliver(IEnumerable<WorldDelivery> deliveries, IReadOnlyCollection<GatewayPeerSession> peers)
    {
        var connections = peers.Where(p => !p.Replaced && (!p.Player.InWorld || p.InWorld))
            .GroupBy(p => p.Player).ToDictionary(g => g.Key, g => g.First());
        var projected = new List<OutboundDelivery>();
        foreach (var d in deliveries)
        {
            if (!connections.TryGetValue(d.Target, out var connection)) continue;
            if (d.Message is GmsEndGameReply { Ok: true })
            {
                if (connection.OriginalClient)
                    projected.Add(new(connection, 0, new WorldReturnToSelectionNotice()));
                connection.WorldEpoch = 0;
                connection.SelectedCharacterId = null;
                connection.SelectedLineIndex = null;
                connection.PendingStartTransactionId = 0;
            }
            projected.Add(new(connection, 0, d.Message));
        }
        return projected.ToArray();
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
        if (session.Replaced || (request is not ILobbyRequest && !session.InWorld)) return [];
        try
        {
            return request switch
            {
                ILobbyRequest lobbyRequest => lobby.HandleGmsMessage(session, lobbyRequest, allPeers, sightRadius),
                PrivateChatMessage chat => Social.HandlePrivateChat(session, chat, allPeers),
                SelectTarget target => Deliver(Game.SelectTarget(session.Player, target.TargetId, sightRadius), allPeers),
                ChangeMoveMethod move => Deliver(Game.ChangeMoveMethod(session.Player, move.Method, sightRadius), allPeers),
                WorldSkillTaskCommand skill => Deliver(Game.Cast(session.Player, new(skill.SkillId, skill.TargetId), sightRadius), allPeers),
                WorldTaskCommand task => Deliver(Game.Move(session.Player, new(task.StartsMovement, task.StopsMovement,
                    new(task.X, task.Y, task.Z), task.AreaId, task.Predicted), sightRadius), allPeers),
                OpenLoot loot => Deliver(Game.OpenLoot(session.Player, loot.TargetId), allPeers),
                TakeAllLoot => Deliver(Game.TakeLoot(session.Player), allPeers),
                ReviveAtPortal => Deliver(Game.Revive(session.Player, sightRadius), allPeers),
                CancelState cancel => Deliver(Game.CancelState(session.Player, cancel.Serial), allPeers),
                MoveItem item => Deliver(Game.MoveInventory(session.Player, item.Source, item.Destination, sightRadius), allPeers),
                ToggleAvatar avatar => Deliver(Game.ToggleAvatar(session.Player, avatar.FlagIndex, sightRadius), allPeers),
                UseItem item => DeliverItemUse(session, item.Position, Game.UseInventoryItem(session.Player, item.Position)),
                AcceptQuest quest => Deliver(Game.AcceptQuest(session.Player, quest.QuestId), allPeers),
                CompleteQuest quest => Deliver(Game.CompleteQuest(session.Player, quest.QuestId), allPeers),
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

    private static OutboundDelivery[] DeliverItemUse(GatewayPeerSession session, ushort position,
        IReadOnlyList<ServerMessage>? messages) => messages == null ? [] :
        [new(session, 0, new InventoryUnlock(position)), .. messages.Select(message => new OutboundDelivery(session, 0, message))];
}
