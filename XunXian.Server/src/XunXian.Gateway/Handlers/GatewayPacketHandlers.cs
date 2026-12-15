using System.Security.Cryptography;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Sight;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Session
{
}

namespace XunXian.Gateway.Handlers
{
    using XunXian.Gateway.Session;

    public sealed record OutboundDelivery(GatewayPeerSession Target, int Channel, byte[] Payload);

    public delegate IReadOnlyList<byte[]> GatewayPacketHandler(GatewayPeerSession session, ReadOnlySpan<byte> payload);

    public sealed class GatewayPacketHandlers
    {
        private readonly Dictionary<(byte Channel, byte Opcode), GatewayPacketHandler> handlers = [];
        private readonly OfflineControlPlane controlPlane;
        private readonly GatewayLineRouter lines;
        private readonly GatewaySightSync sightSync;
        private readonly SavedScene? scene;
        private readonly SkillCatalog? skills;
        private int nextTransactionId = 1000;

        public GatewayPacketHandlers(
            OfflineControlPlane controlPlane,
            GatewayLineRouter lines,
            GatewaySightSync? sightSync = null,
            SavedScene? scene = null,
            SkillCatalog? skills = null)
        {
            this.controlPlane = controlPlane;
            this.lines = lines;
            this.sightSync = sightSync ?? new GatewaySightSync();
            this.scene = scene;
            this.skills = skills;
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

        public IReadOnlyList<OutboundDelivery> DispatchChannel(
            GatewayPeerSession session,
            int channel,
            ReadOnlySpan<byte> message,
            IReadOnlyCollection<GatewayPeerSession> allPeers,
            double sightRadius = 60.0)
        {
            if (channel == 1 && message.Length >= 2 && message[0] == 0x01 && message[1] == 0x01)
            {
                return HandlePrivateChat(session, message, allPeers);
            }

            if (channel == 0 && message.Length >= 3 &&
                (message[0] == NativeAppCodecs.RouteChannelNormal || message[0] == NativeAppCodecs.RouteChannelHigh))
            {
                var (_, routeIdx, body) = NativeAppCodecs.UnwrapClientRoute(message);
                if (routeIdx == NativeAppCodecs.RouteGms)
                {
                    return HandleGmsMessage(session, body, allPeers, sightRadius);
                }
                return HandleWorldMessage(session, body, allPeers, sightRadius);
            }

            var legacyReplies = Dispatch(session, message);
            return legacyReplies.Select(r => new OutboundDelivery(session, channel, r)).ToArray();
        }

        private IReadOnlyList<OutboundDelivery> HandleGmsMessage(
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
                deliveries.Add(new OutboundDelivery(session, 0, BuildPlayerCreatePacket(session)));

                SyncSightForMove(session, allPeers, sightRadius, deliveries);
                return deliveries;
            }

            return [];
        }

        private IReadOnlyList<OutboundDelivery> HandleWorldMessage(
            GatewayPeerSession session,
            ReadOnlySpan<byte> body,
            IReadOnlyCollection<GatewayPeerSession> allPeers,
            double sightRadius)
        {
            if (body.IsEmpty) return [];
            var deliveries = new List<OutboundDelivery>();

            if (body[0] == 0x4A && body.Length == 52 && body[1] == 0x02)
            {
                var skillCmd = NativeAppCodecs.DecodeWorldSkillTask(body);
                if (skills != null)
                {
                    _ = skills[196, skillCmd.SkillId];
                }
                var castPacket = GatewayWorldEntry.EncodeSkillStart(
                    (ushort)session.AutoId,
                    skillCmd.SkillId,
                    skillCmd.TargetId,
                    0,
                    skillCmd.ClientTick,
                    0,
                    skillCmd.AimXyz.X,
                    skillCmd.AimXyz.Z,
                    skillCmd.AimNavigation);
                deliveries.Add(new OutboundDelivery(session, 0, castPacket));
                var peersInScene = allPeers
                    .Where(p => p.InWorld && p.SceneId == session.SceneId && p.HandshakeState == PeerHandshakeState.Established)
                    .ToArray();
                var snapshots = peersInScene.Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position)).ToArray();
                var observer = new SightSnapshotPeer(session.CharacterId, session.AutoId, session.Position);
                var query = GatewaySight.Nearby(snapshots, [], sightRadius, observer).First();
                var byAutoId = peersInScene.ToDictionary(p => p.AutoId);
                foreach (int nearbyAutoId in query.NearbyPlayers.Keys)
                {
                    if (byAutoId.TryGetValue(nearbyAutoId, out var nearbyPeer))
                    {
                        deliveries.Add(new OutboundDelivery(nearbyPeer, 0, castPacket));
                    }
                }
                return deliveries;
            }

            if (body[0] == 0x4A && body.Length == 28)
            {
                var task = NativeAppCodecs.DecodeWorldTask(body);
                if (task.Task == 4)
                {
                    session.Position = new Vec3F(task.X, task.Y, task.Z);
                    if (task.AreaId != 0) session.AreaId = task.AreaId;
                    if (scene != null && session.SceneMember != null)
                    {
                        scene.Move(session.SceneMember, scene.Revision(session.SceneMember), session.NextOperationId++, task.X, task.Y, task.Z);
                    }
                }
                SyncSightForMove(session, allPeers, sightRadius, deliveries);
                return deliveries;
            }

            if (body.Length == 6 && body[0] == 0x2C && body[1] == 0x01)
            {
                _ = NativeAppCodecs.DecodeWorldReturnToSelection(body);
                PersistSessionSave(session);
                RemoveFromSight(session, allPeers, deliveries);
                session.InWorld = false;
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsEndGameReply(true)));
                return deliveries;
            }

            return [];
        }

        private IReadOnlyList<OutboundDelivery> HandlePrivateChat(
            GatewayPeerSession session,
            ReadOnlySpan<byte> body,
            IReadOnlyCollection<GatewayPeerSession> allPeers)
        {
            var req = NativeAppCodecs.DecodePrivateChatReq(body);
            var target = allPeers.FirstOrDefault(p =>
                p.HandshakeState == PeerHandshakeState.Established &&
                string.Equals(p.CharacterName, req.PeerName, StringComparison.Ordinal));
            if (target == null) return [];

            var packet = NativeAppCodecs.EncodePrivateChatDelivery(session.CharacterName, req.Text, vip: 0);
            return [new OutboundDelivery(target, 1, packet)];
        }

        public void SyncSightForMove(
            GatewayPeerSession observer,
            IReadOnlyCollection<GatewayPeerSession> allPeers,
            double sightRadius,
            List<OutboundDelivery> deliveries)
        {
            var onlineInScene = allPeers
                .Where(p => p.InWorld && p.SceneId == observer.SceneId && p.HandshakeState == PeerHandshakeState.Established)
                .ToArray();
            var snapshots = onlineInScene
                .Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position))
                .ToArray();
            var byAutoId = onlineInScene.ToDictionary(p => p.AutoId);

            foreach (var query in GatewaySight.Nearby(snapshots, [], sightRadius))
            {
                if (!byAutoId.TryGetValue(query.Observer.AutoId, out var peer)) continue;
                var diff = sightSync.UpdateObserver(query);
                foreach (int enteredAutoId in diff.EnteredPlayers)
                {
                    if (byAutoId.TryGetValue(enteredAutoId, out var enteredPeer))
                    {
                        deliveries.Add(new OutboundDelivery(peer, 0, BuildPlayerCreatePacket(enteredPeer)));
                    }
                }
                foreach (int leftAutoId in diff.LeftPlayers)
                {
                    deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)leftAutoId)));
                }
            }
        }

        public void RemoveFromSight(
            GatewayPeerSession leaving,
            IReadOnlyCollection<GatewayPeerSession> allPeers,
            List<OutboundDelivery> deliveries)
        {
            sightSync.RemoveObserver(leaving.CharacterId);
            var remaining = allPeers
                .Where(p => p.InWorld && p.SceneId == leaving.SceneId && p.CharacterId != leaving.CharacterId && p.HandshakeState == PeerHandshakeState.Established)
                .ToArray();
            var snapshots = remaining
                .Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position))
                .ToArray();
            var byAutoId = remaining.ToDictionary(p => p.AutoId);

            foreach (var query in GatewaySight.Nearby(snapshots, [], 1_000_000.0))
            {
                if (!byAutoId.TryGetValue(query.Observer.AutoId, out var peer)) continue;
                var diff = sightSync.UpdateObserver(query);
                foreach (int leftAutoId in diff.LeftPlayers)
                {
                    deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)leftAutoId)));
                }
            }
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

        private static byte[] BuildPlayerCreatePacket(GatewayPeerSession peer) =>
            GatewayWorldEntry.EncodePlayerCreate(
                (ushort)peer.AutoId,
                (ushort)peer.Appearance.Model,
                (byte)peer.Appearance.Level,
                (byte)peer.Appearance.Career,
                (peer.Position.X, peer.Position.Y, peer.Position.Z),
                peer.AreaId == 0 ? 1UL : peer.AreaId,
                peer.CharacterId,
                string.IsNullOrEmpty(peer.CharacterName) ? $"p{peer.CharacterId}" : peer.CharacterName);

        private static ulong DeriveStableId(string account)
        {
            var hash = SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(account));
            return 1000UL + (BitConverter.ToUInt32(hash, 0) % 1000000UL);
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
}
