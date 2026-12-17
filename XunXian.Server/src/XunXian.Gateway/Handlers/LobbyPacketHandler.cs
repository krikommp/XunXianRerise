using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;
using XunXian.Protocol;

namespace XunXian.Gateway.Handlers;

public sealed class LobbyPacketHandler
{
    private readonly CharacterDirectory characters;
    private readonly OfflineControlPlane controlPlane;
    private readonly OnlineGame game;
    private readonly IReadOnlySet<int>? clientSyncAttributeIds;
    private readonly Func<int, int, IReadOnlyList<string>?>? tableRowLookup;
    private int nextTransactionId = 1000;


    public NewCharacterSetup? CharacterSetup { private get => characters.Setup; set => characters.Setup = value; }

    public LobbyPacketHandler(
        OfflineControlPlane controlPlane,
        OnlineGame game,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null)
    {
        this.controlPlane = controlPlane;
        this.game = game;
        characters = new(controlPlane);
        this.clientSyncAttributeIds = clientSyncAttributeIds;
        this.tableRowLookup = tableRowLookup;
    }

    private OutboundDelivery LineList(GatewayPeerSession session)
    {
        if (session.RoutedLine == null && game.Lines is {} lines)
            return new(session, 0, new GmsLineList(lines.All
                .OrderByDescending(line => line.WireIndex == lines.Default)
                .Select(line => new GmsLineEntry(line.WireIndex, line.Name)).ToArray()));
        int line = session.RoutedLine ?? session.GzsIndex;
        return new(session, 0, new GmsLineList(line, game.Lines?.Name(checked((byte)line))));
    }

    public IReadOnlyList<OutboundDelivery> HandleGmsMessage(
        GatewayPeerSession session,
        ILobbyRequest request,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var deliveries = new List<OutboundDelivery>();

        if (request is GmsLoginRequest login)
        {
            if (session.LoggedIn || string.IsNullOrWhiteSpace(login.Account)) return [];
            session.AccountId = CharacterDirectory.AccountId(login.Account);
            session.CharacterId = characters.Resolve(session.AccountId);
            if (characters.Read(session.AccountId, session.CharacterId) is {} owned)
                session.GzsIndex = SavedLocation.Read(SaveDocument.Parse(owned)).Line ?? 0;
            else session.GzsIndex = session.RoutedLine ?? game.Lines?.Default ?? 1;
            session.LoggedIn = true;
            if (session.OriginalClient)
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsLoginReply(1, (uint)session.ClientId, session.AccountId)));
                return deliveries;
            }
            deliveries.Add(new OutboundDelivery(session, 0, new GmsLoginReply(0, (uint)session.ClientId, session.AccountId)));
            deliveries.Add(LineList(session));
            return deliveries;
        }

        if (!session.LoggedIn || session.InWorld) return [];
        if (request is ListLines)
        {
            deliveries.Add(LineList(session));
            return deliveries;
        }

        if (request is CharacterInfo)
        {
            if (session.OriginalClient)
            {
                var existing = characters.Read(session.AccountId, session.CharacterId);
                if (existing != null)
                {
                    session.Player.Restore(existing, tableRowLookup);
                }
                foreach (ulong character in characters.Owned(session.AccountId))
                {
                    if (characters.Read(session.AccountId, character) is {} save)
                        deliveries.Add(new OutboundDelivery(session, 0, new GmsCharacterPreview(character, new(save), OriginalClient: true)));
                }
                deliveries.Add(new OutboundDelivery(session, 0, new GmsCharInfoReply(0, existing == null ? 0 : session.CharacterId)));
                return deliveries;
            }
            var blob = characters.Read(session.AccountId, session.CharacterId);
            if (blob == null) return [new(session, 0, new GmsCharInfoReply(0, 0))];
            deliveries.Add(new OutboundDelivery(session, 0, new GmsCharInfoReply(0, session.CharacterId)));
            deliveries.Add(new OutboundDelivery(session, 0, new GmsCharacterPreview(session.CharacterId, new(blob))));
            return deliveries;
        }
        if (request is GmsCreateCharRequest req)
        {
            if (session.SelectedCharacterId.HasValue || CharacterSetup is not {} setup ||
                (session.RoutedLine is byte routed && req.Line != routed) ||
                !game.MaySelect(req.Line, setup.SceneId, checked((byte)session.GzsIndex)))
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsCreateCharacterResult(false)));
                return deliveries;
            }
            CharacterCreation? created;
            try
            {
                created = characters.Create(session.AccountId, req.Name, req.Line, req.Model, req.Career);
            }
            catch (Exception error) when (error is ArgumentException or IOException or InvalidDataException or KeyNotFoundException or FormatException or OverflowException)
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsCreateCharacterResult(false)));
                return deliveries;
            }
            if (created == null)
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsCreateCharacterResult(false)));
                return deliveries;
            }
            byte[] blob = created.Save;
            session.CharacterId = created.CharacterId;
            session.Player.Restore(blob, tableRowLookup);
            deliveries.Add(new OutboundDelivery(session, 0, new GmsCreateCharacterResult(true)));
            deliveries.Add(new OutboundDelivery(session, 0, new GmsCharacterPreview(session.CharacterId, new(blob), OriginalClient: session.OriginalClient)));
            return deliveries;
        }
        if (request is GmsSelectCharRequest select)
        {
            if (select.CharacterId <= 0 || characters.Read(session.AccountId, (ulong)select.CharacterId) is not { } selected)
                return [new(session, 0, new GmsSelectCharReply(1, select.CharacterId))];
            session.CharacterId = (ulong)select.CharacterId;
            session.Player.Restore(selected, tableRowLookup);
            session.SelectedCharacterId = session.CharacterId;
            session.SelectedLineIndex = null;
            deliveries.Add(new OutboundDelivery(session, 0, new GmsSelectCharReply(0, select.CharacterId)));
            return deliveries;
        }

        if (request is SelectLine(var requestedLine))
        {
            byte expectedLine = (byte)session.GzsIndex;
            if (session.SelectedCharacterId.HasValue && (session.RoutedLine == null || session.RoutedLine == requestedLine) &&
                game.MaySelect(requestedLine, checked((ushort)session.SceneId), expectedLine))
            {
                session.SelectedLineIndex = requestedLine;
                deliveries.Add(new OutboundDelivery(session, 0, new GmsSelectLineResult(true)));
            }
            else
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsSelectLineResult(false)));
            }
            return deliveries;
        }

        if (request is StartGame)
        {
            int tid = Interlocked.Increment(ref nextTransactionId);
            session.PendingStartTransactionId = tid;
            deliveries.Add(new OutboundDelivery(session, 0, new GmsStartVerification(tid)));
            return deliveries;
        }

        if (request is ConfirmStart confirm)
        {
            int tid = confirm.TransactionId;
            var blob = characters.Read(session.AccountId, session.CharacterId);
            if (tid == 0 || tid != session.PendingStartTransactionId || blob == null ||
                session.SelectedCharacterId != session.CharacterId ||
                (session.OriginalClient && session.SelectedLineIndex == null) ||
                (session.RoutedLine != null && session.SelectedLineIndex != null && session.SelectedLineIndex != session.RoutedLine))
            {
                deliveries.Add(new OutboundDelivery(session, 0, new GmsStartResult(session.OriginalClient ? (byte)2 : (byte)1, session.OriginalClient ? (ushort)0 : null)));
                return deliveries;
            }
            session.PendingStartTransactionId = 0;
            session.Player.UsesNativeWorldFeatures = session.OriginalClient;
            var desiredLine = session.SelectedLineIndex ?? session.RoutedLine;
            var entry = game.Resume(session.AccountId, session.CharacterId, blob, sightRadius, desiredLine)
                ?? game.Enter(session.Player, blob, sightRadius, desiredLine);
            if (entry == null) return [new(session, 0, new GmsStartResult(2, 0))];
            foreach (var old in allPeers.Where(p => p != session && p.Player == entry.Player)) old.Replaced = true;
            session.Player = entry.Player;
            session.WorldEpoch = entry.Player.SessionEpoch;
            session.Player.UsesNativeWorldFeatures = session.OriginalClient;
            blob = entry.Save;

            if (session.OriginalClient)
            {
                deliveries.Add(new OutboundDelivery(session, 0, new WorldLoad(new(blob), WorldLoadMode.ClientSnapshot)));

                var attrs = PlayerAttributes.Read(blob);
                foreach (int attrId in attrs.Keys.OrderBy(k => k))
                {
                    if (clientSyncAttributeIds != null && !clientSyncAttributeIds.Contains(attrId))
                        continue;
                    deliveries.Add(new OutboundDelivery(session, 0, new PlayerAttribute((ushort)attrId, attrs[attrId])));
                }

                deliveries.Add(new OutboundDelivery(session, 0, new SceneInit(
                    (ushort)session.SceneId,
                    1,
                    (ushort)session.AutoId,
                    session.Position.X,
                    session.Position.Z,
                    0)));
                deliveries.Add(new OutboundDelivery(session, 0, OnlineMovement.BuildPlayerCreate(session.Player)));
                deliveries.Add(new OutboundDelivery(session, 0, new CharacterCreateFollowup((ushort)session.AutoId)));
                deliveries.Add(new OutboundDelivery(session, 0, new GmsStartResult(1, QueueSize: null)));
                deliveries.AddRange(GatewayPacketHandlers.Deliver(entry.Deliveries, allPeers));
                return deliveries;
            }

            deliveries.Add(new OutboundDelivery(session, 0, new GmsStartResult(0, 0)));
            deliveries.Add(new OutboundDelivery(session, 0, new WorldLoad(new(blob), WorldLoadMode.SavedSnapshot)));
            deliveries.Add(new OutboundDelivery(session, 0, new SceneInit(
                (ushort)session.SceneId,
                (ushort)session.SceneId,
                (ushort)session.AutoId,
                session.Position.X,
                session.Position.Z,
                0)));
            deliveries.Add(new OutboundDelivery(session, 0, OnlineMovement.BuildPlayerCreate(session.Player)));

            deliveries.AddRange(GatewayPacketHandlers.Deliver(entry.Deliveries, allPeers));
            return deliveries;
        }

        return [];
    }

    public IReadOnlyList<OutboundDelivery> HandleReturnToSelection(
        GatewayPeerSession session,
        IReadOnlyCollection<GatewayPeerSession> allPeers)
    {
        return session.InWorld ? GatewayPacketHandlers.Deliver(game.RequestExit(session.Player), allPeers) : [];
    }

    internal void LeaveWorld(GatewayPeerSession session, IReadOnlyCollection<GatewayPeerSession> allPeers, List<OutboundDelivery> deliveries)
    {
        if (session.InWorld)
            deliveries.AddRange(GatewayPacketHandlers.Deliver(game.Leave(session.Player), allPeers));
        session.SelectedCharacterId = null;
        session.SelectedLineIndex = null;
    }

    public IReadOnlyList<OutboundDelivery> TransferPlayerToScene(
        GatewayPeerSession session,
        ushort targetSceneId,
        Vec3F targetPos,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        if (!session.InWorld) return [];
        var current = controlPlane.ReadCharacter(session.AccountId, session.CharacterId)
            ?? throw new InvalidDataException("missing owned character");
        return GatewayPacketHandlers.Deliver(game.Transfer(session.Player, targetSceneId, targetPos, current.Save,
            blob => controlPlane.UpdateCharacter(current, blob), sightRadius), allPeers);
    }

    public void PersistSessionSave(GatewayPeerSession session)
    {
        if (!session.InWorld) return;
        game.SaveSession(session.Player);
    }

}
