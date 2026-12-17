using global::Server;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Scenes;
using XunXian.Protocol;

namespace XunXian.Gateway.Handlers;

public sealed record OutboundDelivery(GatewayPeerSession Target, int Channel, ServerMessage Message);

public sealed class GatewayPacketHandlers
{
    private readonly LobbyPacketHandler lobby;
    public OnlineGame Game { get; }

    public GatewayPacketHandlers(OnlineGame game)
    {
        Game = game;
        lobby = new LobbyPacketHandler(Game);
    }

    internal static OutboundDelivery[] Deliver(IEnumerable<WorldDelivery> deliveries, IReadOnlyCollection<GatewayPeerSession> peers)
    {
        if (deliveries is IReadOnlyCollection<WorldDelivery> batch)
        {
            if (batch.Count == 0) return [];
            if (batch.Count == 1)
            {
                var delivery = batch.First();
                foreach (var peer in peers)
                    if (peer.Player == delivery.Target && CanDeliver(peer))
                        return NeedsExitNotice(peer, delivery.Message)
                            ? [new(peer, 0, new WorldReturnToSelectionNotice()), new(peer, 0, delivery.Message)]
                            : [new(peer, 0, delivery.Message)];
                return [];
            }
        }
        var connections = new Dictionary<OnlinePlayer, GatewayPeerSession>();
        foreach (var peer in peers)
            if (CanDeliver(peer))
                connections.TryAdd(peer.Player, peer);
        return Deliver(deliveries, connections);
    }

    internal static OutboundDelivery[] Deliver(IEnumerable<WorldDelivery> deliveries,
        IReadOnlyDictionary<OnlinePlayer, GatewayPeerSession> connections)
    {
        if (deliveries is IReadOnlyCollection<WorldDelivery> { Count: 0 }) return [];
        var projected = new List<OutboundDelivery>();
        foreach (var delivery in deliveries)
        {
            if (!connections.TryGetValue(delivery.Target, out var connection) || !CanDeliver(connection)) continue;
            if (NeedsExitNotice(connection, delivery.Message))
                projected.Add(new(connection, 0, new WorldReturnToSelectionNotice()));
            projected.Add(new(connection, 0, delivery.Message));
        }
        return projected.ToArray();
    }

    private static bool CanDeliver(GatewayPeerSession peer) => !peer.Replaced && (!peer.Player.InWorld || peer.InWorld);

    private static bool NeedsExitNotice(GatewayPeerSession peer, ServerMessage message) =>
        peer.OriginalClient && message is GmsEndGameReply { Ok: true };

    internal static void ApplyExitTransitions(IEnumerable<OutboundDelivery> deliveries)
    {
        foreach (var delivery in deliveries)
            if (delivery.Message is GmsEndGameReply { Ok: true })
                delivery.Target.ClearWorldSelection();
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
                PrivateChatMessage chat => DeliverPrivateChat(session, chat, allPeers),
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
                ReturnToSelection => ReturnToLobby(session, allPeers),
                _ => []
            };
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
        {
            Console.Error.WriteLine($"GATEWAY {request?.GetType().Name} failed for slot {session.PeerSlot}: {error.Message}");
            return request is UseItem item ? [new(session, 0, new InventoryUnlock(item.Position))] : [];
        }
    }

    private OutboundDelivery[] ReturnToLobby(GatewayPeerSession session, IReadOnlyCollection<GatewayPeerSession> allPeers)
    {
        var deliveries = Deliver(Game.RequestExit(session.Player), allPeers);
        ApplyExitTransitions(deliveries);
        return deliveries;
    }

    private static OutboundDelivery[] DeliverItemUse(GatewayPeerSession session, ushort position,
        IReadOnlyList<ServerMessage>? messages) => messages == null ? [] :
        [new(session, 0, new InventoryUnlock(position)), .. messages.Select(message => new OutboundDelivery(session, 0, message))];

    private OutboundDelivery[] DeliverPrivateChat(GatewayPeerSession session, PrivateChatMessage chat,
        IReadOnlyCollection<GatewayPeerSession> peers)
    {
        var connections = new Dictionary<OnlinePlayer, GatewayPeerSession>();
        foreach (var peer in peers)
            if (peer.InWorld && peer.HandshakeState == PeerHandshakeState.Established)
                connections.TryAdd(peer.Player, peer);
        var message = Game.SendPrivateMessage(session.Player, chat.PeerName, chat.Text, connections.Keys);
        return message == null ? [] :
            [new(connections[message.Recipient], 1, new PrivateChatDelivery(message.SenderName, message.Text, message.Vip))];
    }
}
