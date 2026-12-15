using System.Security.Cryptography;
using System.Text;
using Server;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed class LobbyPacketHandler
{
    private readonly OfflineControlPlane controlPlane;
    private readonly GatewayLineRouter lines;
    private readonly SavedScene? scene;
    private readonly WorldMovementHandler movement;
    private int nextTransactionId = 1000;

    public LobbyPacketHandler(
        OfflineControlPlane controlPlane,
        GatewayLineRouter lines,
        SavedScene? scene,
        WorldMovementHandler movement)
    {
        this.controlPlane = controlPlane;
        this.lines = lines;
        this.scene = scene;
        this.movement = movement;
    }

    public IReadOnlyList<OutboundDelivery> HandleGmsMessage(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        if (body.IsEmpty) return [];
        byte op = body[0];
        var deliveries = new List<OutboundDelivery>();

        if (op == 0x03)
        {
            var req = NativeAppCodecs.DecodeGmsLoginReq(body);
            session.AccountName = req.Account;
            if (session.AccountId == 0)
            {
                session.AccountId = DeriveStableId(req.Account);
            }
            if (session.CharacterId == 0)
            {
                session.CharacterId = 100000 + session.AccountId;
            }
            if (string.IsNullOrEmpty(session.CharacterName))
            {
                session.CharacterName = req.Account;
            }
            deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsLoginReply(0, (uint)session.ClientId, session.AccountId)));
            deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CapturedLineList));
            return deliveries;
        }

        if (op == 0x04 && body.Length >= 2)
        {
            byte sub = body[1];
            if (sub == 0x01)
            {
                var blob = LoadOrCreateCharacterBlob(session);
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsCharInfoReply(0, session.CharacterId)));
                deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CharacterPreview(session.CharacterId, blob)));
                return deliveries;
            }
            if (sub == 0x04)
            {
                var req = NativeAppCodecs.DecodeGmsSelectCharReq(body);
                session.CharacterId = (ulong)req.CharacterId;
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsSelectCharReply(0, req.CharacterId)));
                return deliveries;
            }
        }

        if (op == 0x18)
        {
            int tid = Interlocked.Increment(ref nextTransactionId);
            session.PendingStartTransactionId = tid;
            deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartVerify(tid)));
            return deliveries;
        }

        if (op == 0x05)
        {
            int tid = NativeAppCodecs.DecodeGmsConfirmStartReq(body);
            if (tid != session.PendingStartTransactionId)
            {
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(1, null)));
                return deliveries;
            }
            session.InWorld = true;
            if (session.SceneId == 0) session.SceneId = 1;
            if (session.GzsIndex == 0) session.GzsIndex = 1;
            if (session.AutoId == 0) session.AutoId = session.PeerSlot + 1;

            var blob = LoadOrCreateCharacterBlob(session);
            if (scene != null)
            {
                if (!scene.HasSeed(session.CharacterId)) scene.Import(blob);
                session.SceneMember = scene.Enter(session.CharacterId, session.AccountId);
            }
            deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(0, 0)));
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeLoadData(blob, mode: 0, flag: 0, value: 0)));
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeSceneInit(
                (ushort)session.SceneId,
                (ushort)session.SceneId,
                (ushort)session.AutoId,
                session.Position.X,
                session.Position.Z,
                0)));
            deliveries.Add(new OutboundDelivery(session, 0, WorldMovementHandler.BuildPlayerCreatePacket(session)));

            movement.SyncSightForMove(session, allPeers, sightRadius, deliveries);
            return deliveries;
        }

        return [];
    }

    public IReadOnlyList<OutboundDelivery> HandleReturnToSelection(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers)
    {
        _ = NativeAppCodecs.DecodeWorldReturnToSelection(body);
        var deliveries = new List<OutboundDelivery>();
        PersistSessionSave(session);
        movement.RemoveFromSight(session, allPeers, deliveries);
        session.InWorld = false;
        deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsEndGameReply(true)));
        return deliveries;
    }

    public void PersistSessionSave(GatewayPeerSession session)
    {
        if (session.CharacterId == 0) return;
        if (scene != null && session.SceneMember != null)
        {
            var snapshot = scene.Snapshot(session.SceneMember);
            controlPlane.WriteSave(session.CharacterId.ToString(), snapshot);
            scene.Leave(session.SceneMember);
            session.SceneMember = null;
            return;
        }
        var blob = GatewayLobby.FixturePlayerData(
            session.CharacterId,
            session.AccountId,
            string.IsNullOrEmpty(session.CharacterName) ? $"p{session.CharacterId}" : session.CharacterName,
            session.SceneId == 0 ? 1 : session.SceneId,
            session.GzsIndex == 0 ? 1 : session.GzsIndex,
            (session.Position.X, session.Position.Y, session.Position.Z),
            session.Appearance);
        controlPlane.WriteSave(session.CharacterId.ToString(), blob);
    }

    public IReadOnlyList<byte[]> HandleLineListRequest(GatewayPeerSession session, ReadOnlySpan<byte> payload)
    {
        _ = lines;
        return [GatewayLobby.CapturedLineList];
    }

    public IReadOnlyList<byte[]> HandleCharacterPreviewRequest(GatewayPeerSession session, ReadOnlySpan<byte> payload)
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

    private byte[] LoadOrCreateCharacterBlob(GatewayPeerSession session)
    {
        var existing = controlPlane.ReadSave(session.CharacterId.ToString());
        if (existing != null) return existing;
        return GatewayLobby.FixturePlayerData(
            session.CharacterId,
            session.AccountId,
            session.CharacterName,
            session.SceneId == 0 ? 1 : session.SceneId,
            session.GzsIndex == 0 ? 1 : session.GzsIndex,
            (session.Position.X, session.Position.Y, session.Position.Z),
            session.Appearance);
    }

    private static ulong DeriveStableId(string account)
    {
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes(account));
        return 1000UL + (BitConverter.ToUInt32(hash, 0) % 1000000UL);
    }
}
