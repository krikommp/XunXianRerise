using System.Security.Cryptography;
using System.Text;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed class LobbyPacketHandler
{
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936)
        ?? CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    private readonly OfflineControlPlane controlPlane;
    private readonly GatewayLineRouter lines;
    private readonly SavedScene? scene;
    private readonly Func<ushort, byte, SavedScene?>? sceneResolver;
    private readonly IReadOnlySet<int>? clientSyncAttributeIds;
    private readonly Func<int, int, IReadOnlyList<string>?>? tableRowLookup;
    private readonly WorldMovementHandler movement;
    private readonly CombatPacketHandler? combat;
    private static readonly bool TraceEntry = Environment.GetEnvironmentVariable("XUNXIAN_TRACE_ENTRY") == "1";
    private int nextTransactionId = 1000;

    public (ushort SceneId, SceneNavigation Navigation)? EntryNavigation { private get; set; }
    public NewCharacterSetup? CharacterSetup { private get; set; }

    private static void LogEntry(GatewayPeerSession session, FormattableString detail)
    {
        if (TraceEntry && session.OriginalClient)
            Console.WriteLine($"{DateTimeOffset.Now:O} ENTRY peer={session.PeerSlot} {detail.ToString(System.Globalization.CultureInfo.InvariantCulture)}");
    }

    public LobbyPacketHandler(
        OfflineControlPlane controlPlane,
        GatewayLineRouter lines,
        SavedScene? scene,
        WorldMovementHandler movement,
        Func<ushort, byte, SavedScene?>? sceneResolver = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        CombatPacketHandler? combat = null)
    {
        this.controlPlane = controlPlane;
        this.lines = lines;
        this.scene = scene;
        this.movement = movement;
        this.sceneResolver = sceneResolver;
        this.clientSyncAttributeIds = clientSyncAttributeIds;
        this.tableRowLookup = tableRowLookup;
        this.combat = combat;
    }

    public IReadOnlyList<OutboundDelivery> HandleGmsMessage(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        if (body.IsEmpty) return [];
        byte op = body[0];
        if (op is 0x03 or 0x04 or 0x05 or 0x07 or 0x08 or 0x18)
            LogEntry(session, $"request op=0x{op:X2} sub={(op == 0x04 && body.Length >= 2 ? body[1] : 0):X2}");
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
            if (session.OriginalClient)
            {
                TryBindExistingSaveForOriginalClient(session);
            }
            if (string.IsNullOrEmpty(session.CharacterName))
            {
                session.CharacterName = req.Account;
            }
            session.LoggedIn = true;
            if (session.OriginalClient)
            {
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsLoginReply(1, (uint)session.ClientId, session.AccountId)));
                return deliveries;
            }
            deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsLoginReply(0, (uint)session.ClientId, session.AccountId)));
            deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CapturedLineList));
            return deliveries;
        }

        if (op == 0x07)
        {
            deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CapturedLineList));
            return deliveries;
        }

        if (op == 0x04 && body.Length >= 2)
        {
            byte sub = body[1];
            if (sub == 0x01)
            {
                if (session.OriginalClient)
                {
                    var existing = controlPlane.ReadSave(session.CharacterId.ToString());
                    if (existing != null)
                    {
                        HydrateSessionFromSave(session, existing);
                        LogEntry(session, $"preview scene={session.SceneId} line={session.GzsIndex} position=({session.Position.X},{session.Position.Y},{session.Position.Z})");
                        deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CharacterPreview(session.CharacterId, existing, originalClient: true)));
                        deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsCharInfoReply(0, session.CharacterId)));
                    }
                    else
                    {
                        deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsCharInfoReply(0, 0)));
                    }
                    return deliveries;
                }
                var blob = LoadOrCreateCharacterBlob(session);
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsCharInfoReply(0, session.CharacterId)));
                deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CharacterPreview(session.CharacterId, blob)));
                return deliveries;
            }
            if (sub == 0x03)
            {
                var req = NativeAppCodecs.DecodeGmsCreateCharReq(body);
                if (session.SelectedCharacterId.HasValue || req.Line != (session.GzsIndex == 0 ? 1 : session.GzsIndex))
                {
                    deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x04, 0x03, 0x01]));
                    return deliveries;
                }
                if (CharacterSetup == null || controlPlane.ReadSave(session.CharacterId.ToString()) != null)
                {
                    LogEntry(session, $"creation rejected: missing starter configuration or occupied character slot");
                    deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x04, 0x03, 0x01]));
                    return deliveries;
                }

                byte[] blob;
                try
                {
                    blob = CharacterSetup.Create(session.CharacterId, session.AccountId, req.Name, req.Line, req.Model, req.Career);
                    controlPlane.WriteSave(session.CharacterId.ToString(), blob);
                }
                catch (Exception error) when (error is ArgumentException or IOException or InvalidDataException or KeyNotFoundException or FormatException or OverflowException)
                {
                    LogEntry(session, $"creation failed: {error.Message}");
                    deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x04, 0x03, 0x01]));
                    return deliveries;
                }
                HydrateSessionFromSave(session, blob);
                deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x04, 0x03, 0x00]));
                deliveries.Add(new OutboundDelivery(session, 0, GatewayLobby.CharacterPreview(session.CharacterId, blob, originalClient: session.OriginalClient)));
                return deliveries;
            }
            if (sub == 0x04)
            {
                var req = NativeAppCodecs.DecodeGmsSelectCharReq(body);
                session.CharacterId = (ulong)req.CharacterId;
                session.SelectedCharacterId = session.CharacterId;
                session.SelectedLineIndex = null;
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsSelectCharReply(0, req.CharacterId)));
                return deliveries;
            }
        }

        if (op == 0x08)
        {
            byte requestedLine = body.Length >= 2 ? body[1] : (byte)0;
            byte expectedLine = (byte)(session.GzsIndex == 0 ? 1 : session.GzsIndex);
            if (requestedLine == expectedLine && session.SelectedCharacterId.HasValue)
            {
                session.SelectedLineIndex = requestedLine;
                deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x08, 0x01]));
            }
            else
            {
                deliveries.Add(new OutboundDelivery(session, 0, [0x70, 0x08, 0x00]));
            }
            return deliveries;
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
            if (tid != session.PendingStartTransactionId ||
                (session.OriginalClient && (!session.SelectedCharacterId.HasValue || session.SelectedLineIndex != (byte)(session.GzsIndex == 0 ? 1 : session.GzsIndex))))
            {
                LogEntry(session, $"start rejected ticketMatches={tid == session.PendingStartTransactionId} characterSelected={session.SelectedCharacterId.HasValue} line={session.SelectedLineIndex}/{session.GzsIndex}");
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(session.OriginalClient ? (byte)2 : (byte)1, session.OriginalClient ? (ushort)0 : null)));
                return deliveries;
            }
            session.PendingStartTransactionId = 0;
            if (session.SceneId == 0) session.SceneId = 1;
            if (session.GzsIndex == 0) session.GzsIndex = 1;
            if (session.AutoId == 0) session.AutoId = combat?.AllocateActorId() ?? session.PeerSlot + 1;

            var blob = LoadOrCreateCharacterBlob(session);
            bool initialized = false;
            if (session.OriginalClient && CharacterSetup != null)
            {
                try
                {
                    var prepared = CharacterSetup.InitializeIncompleteSave(blob);
                    initialized = !ReferenceEquals(prepared, blob);
                    blob = prepared;
                }
                catch (Exception error) when (error is ArgumentException or IOException or InvalidDataException or KeyNotFoundException or FormatException or OverflowException)
                {
                    LogEntry(session, $"starter initialization failed: {error.Message}");
                    deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(2, 0)));
                    return deliveries;
                }
            }
            HydrateSessionFromSave(session, blob);
            LogEntry(session, $"start scene={session.SceneId} line={session.GzsIndex} position=({session.Position.X},{session.Position.Y},{session.Position.Z})");
            session.Navigation = EntryNavigation is { } navigation && navigation.SceneId == session.SceneId
                ? navigation.Navigation : null;
            session.MoveMethod = 1;
            if (session.OriginalClient && session.Navigation is { } entryNavigation)
            {
                var position = session.Position;
                var marker = new RefreshMarker("player entry", position.X, position.Y, position.Z, "0");
                var placement = entryNavigation.ResolveEntry(marker);
                if (placement == null)
                {
                    LogEntry(session, $"start rejected: unresolved navigation or ground height");
                    deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(2, 0)));
                    return deliveries;
                }
                session.AreaId = placement.NavigationId;
                session.Position = new Vec3F((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
                if (session.Position != position)
                    blob = SaveDelta.Append(blob, SaveWriter.Scalars(new Dictionary<int, object>
                    {
                        [1] = session.Position.X,
                        [2] = session.Position.Y,
                        [3] = session.Position.Z,
                    }));
                LogEntry(session, $"start navigation=0x{session.AreaId:X16} resolvedPosition=({session.Position.X},{session.Position.Y},{session.Position.Z})");
            }
            if (initialized)
            {
                controlPlane.WriteSave(session.CharacterId.ToString(), blob);
                var inventory = SavedInventory.Read(blob);
                LogEntry(session, $"initialized starter save level={session.Appearance.Level} items={inventory.Units.Count} boxes={inventory.Capacities.Count}");
            }
            session.InWorld = true;
            var activeScene = ResolveScene((ushort)session.SceneId, (byte)session.GzsIndex);
            session.ActiveScene = activeScene;
            if (activeScene != null)
            {
                if (!activeScene.HasSeed(session.CharacterId)) activeScene.Import(blob);
                session.SceneMember = activeScene.Enter(session.CharacterId, session.AccountId);
            }

            if (session.OriginalClient)
            {
                var clientLoadBlob = CharacterPreview.EncodeWorldLoad(blob);
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeLoadData(clientLoadBlob, mode: 1, flag: 0, value: 0)));

                var attrs = PlayerAttributes.Read(blob);
                foreach (int attrId in attrs.Keys.OrderBy(k => k))
                {
                    if (clientSyncAttributeIds != null && !clientSyncAttributeIds.Contains(attrId))
                        continue;
                    deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute((ushort)attrId, attrs[attrId])));
                }

                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeSceneInit(
                    (ushort)session.SceneId,
                    1,
                    (ushort)session.AutoId,
                    session.Position.X,
                    session.Position.Z,
                    0)));
                deliveries.Add(new OutboundDelivery(session, 0, WorldMovementHandler.BuildPlayerCreatePacket(session)));
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)session.AutoId)));
                deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsStartResult(1, queueSize: null)));
                movement.SyncSightForMove(session, allPeers, sightRadius, deliveries);
                if (combat != null)
                {
                    foreach (var npc in combat.GetNpcsInScene(session.SceneId))
                    {
                        if (!npc.Actor.IsAlive) continue;
                        if (Vec3F.DistanceXZ(session.Position, npc.Position) > sightRadius) continue;
                        LogEntry(session, $"spawn npc={npc.ObjectId} template={npc.TemplateId} position=({npc.Position.X},{npc.Position.Y},{npc.Position.Z}) nav=0x{npc.NavId:X16}");
                        deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeNpcCreate(
                            (ushort)npc.ObjectId,
                            (ushort)npc.TemplateId,
                            (byte)npc.Level,
                            (npc.Position.X, npc.Position.Y, npc.Position.Z),
                            npc.NavId,
                            npc.Name)));
                        deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)npc.ObjectId)));
                    }
                }
                LogEntry(session, $"prepared world entry scene={session.SceneId} messages={deliveries.Count}");
                return deliveries;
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
        session.Navigation = null;
        session.RageClock = new();
        session.OnlineCast = null;
        session.SkillRageStates.Clear();
        session.ActiveStates.Clear();
        deliveries.Add(new OutboundDelivery(session, 0, NativeAppCodecs.EncodeGmsEndGameReply(true)));
        return deliveries;
    }

    public IReadOnlyList<OutboundDelivery> TransferPlayerToScene(
        GatewayPeerSession session,
        ushort targetSceneId,
        Vec3F targetPos,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var deliveries = new List<OutboundDelivery>();
        PersistSessionSave(session);
        movement.RemoveFromSight(session, allPeers, deliveries);

        session.SceneId = targetSceneId;
        session.Navigation = EntryNavigation is { } navigation && navigation.SceneId == targetSceneId
            ? navigation.Navigation : null;
        session.Position = targetPos;
        byte gzs = (byte)(session.GzsIndex == 0 ? 1 : session.GzsIndex);
        session.GzsIndex = gzs;

        var blob = LoadOrCreateCharacterBlob(session);
        blob = SaveDelta.Append(blob, SaveWriter.Scalars(new Dictionary<int, object>
        {
            [1] = targetPos.X,
            [2] = targetPos.Y,
            [3] = targetPos.Z,
            [28] = targetSceneId,
            [36] = gzs,
        }));
        controlPlane.WriteSave(session.CharacterId.ToString(), blob);

        var nextScene = ResolveScene(targetSceneId, gzs);
        session.ActiveScene = nextScene;
        if (nextScene != null)
        {
            if (!nextScene.HasSeed(session.CharacterId)) nextScene.Import(blob);
            session.SceneMember = nextScene.Enter(session.CharacterId, session.AccountId);
        }

        deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeSceneInit(
            targetSceneId, 1, (ushort)session.AutoId, targetPos.X, targetPos.Z, 0)));
        deliveries.Add(new OutboundDelivery(session, 0, WorldMovementHandler.BuildPlayerCreatePacket(session)));
        if (session.OriginalClient)
        {
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)session.AutoId)));
        }
        movement.SyncSightForMove(session, allPeers, sightRadius, deliveries);

        if (combat != null)
        {
            foreach (var npc in combat.GetNpcsInScene(session.SceneId))
            {
                if (!npc.Actor.IsAlive) continue;
                if (Vec3F.DistanceXZ(session.Position, npc.Position) > sightRadius) continue;
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeNpcCreate(
                    (ushort)npc.ObjectId,
                    (ushort)npc.TemplateId,
                    (byte)npc.Level,
                    (npc.Position.X, npc.Position.Y, npc.Position.Z),
                    npc.NavId,
                    npc.Name)));
                if (session.OriginalClient)
                {
                    deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)npc.ObjectId)));
                }
            }
        }

        return deliveries;
    }

    public void PersistSessionSave(GatewayPeerSession session)
    {
        if (session.CharacterId == 0) return;
        var activeScene = session.ActiveScene ?? scene;
        if (activeScene != null && session.SceneMember != null)
        {
            var snapshot = activeScene.Snapshot(session.SceneMember);
            if (session.HasCombatSaveUpdates)
            {
                var latest = controlPlane.ReadSave(session.CharacterId.ToString());
                if (latest != null)
                {
                    var snapDoc = SaveDocument.Parse(snapshot);
                    var scalars = new Dictionary<int, object>();
                    if (snapDoc.Scalar(1) is float sx) scalars[1] = sx;
                    if (snapDoc.Scalar(2) is float sy) scalars[2] = sy;
                    if (snapDoc.Scalar(3) is float sz) scalars[3] = sz;
                    if (snapDoc.Scalar(28) is ushort sid) scalars[28] = sid;
                    if (snapDoc.Scalar(36) is byte gzs) scalars[36] = gzs;
                    snapshot = scalars.Count > 0 ? SaveDelta.Append(latest, SaveWriter.Scalars(scalars)) : latest;
                }
                session.HasCombatSaveUpdates = false;
            }
            controlPlane.WriteSave(session.CharacterId.ToString(), snapshot);
            activeScene.Leave(session.SceneMember);
            session.SceneMember = null;
            session.ActiveScene = null;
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

    private SavedScene? ResolveScene(ushort sceneId, byte gzsIndex) =>
        sceneResolver != null ? sceneResolver(sceneId, gzsIndex) : scene;

    private void TryBindExistingSaveForOriginalClient(GatewayPeerSession session)
    {
        if (controlPlane.ReadSave(session.CharacterId.ToString()) != null) return;
        if (session.ClientId > 0)
        {
            var byClientId = controlPlane.ReadSave(session.ClientId.ToString());
            if (byClientId != null)
            {
                HydrateSessionFromSave(session, byClientId);
                return;
            }
        }
        if (controlPlane.SaveDir == null || !Directory.Exists(controlPlane.SaveDir)) return;
        var files = Directory.GetFiles(controlPlane.SaveDir, "*.v11.bin");
        if (files.Length == 1)
        {
            var blob = File.ReadAllBytes(files[0]);
            HydrateSessionFromSave(session, blob);
        }
    }

    private void HydrateSessionFromSave(GatewayPeerSession session, byte[] blob)
    {
        var doc = SaveDocument.Parse(blob);
        var attrs = PlayerAttributes.Read(doc);
        if (doc.Scalar(4) is ulong onlyId && onlyId > 0) session.CharacterId = onlyId;
        if (doc.Scalar(5) is ulong accountId && accountId > 0) session.AccountId = accountId;
        if (doc.Scalar(7) is byte[] nameBytes && nameBytes.Length > 0) session.CharacterName = Gbk.GetString(nameBytes);
        if (doc.Scalar(28) is ushort sid && sid > 0) session.SceneId = sid;
        if (doc.Scalar(36) is byte gzs && gzs > 0) session.GzsIndex = gzs;
        float px = doc.Scalar(1) is float fx ? fx : session.Position.X;
        float py = doc.Scalar(2) is float fy ? fy : session.Position.Y;
        float pz = doc.Scalar(3) is float fz ? fz : session.Position.Z;
        session.Position = new Vec3F(px, py, pz);

        int model = attrs.GetValueOrDefault(PlayerAttributeIds.Model, session.Appearance.Model);
        int level = attrs.GetValueOrDefault(PlayerAttributeIds.Level, session.Appearance.Level);
        int career = attrs.GetValueOrDefault(PlayerAttributeIds.Career, session.Appearance.Career);
        session.Appearance = (model, level, career);
        if (attrs.TryGetValue(PlayerAttributeIds.Health, out int hp))
        {
            session.CombatHealth = hp;
            if (hp > 0) session.MaxHealth = Math.Max(session.MaxHealth, hp);
        }
        if (attrs.TryGetValue(PlayerAttributeIds.Mana, out int mp))
        {
            session.CombatMana = mp;
            if (mp > 0) session.MaxMana = Math.Max(session.MaxMana, mp);
        }
        if (attrs.TryGetValue(10, out int stam))
        {
            session.Stamina = stam;
            if (stam > 0) session.MaxStamina = Math.Max(session.MaxStamina, stam);
        }
        if (doc.Scalar(30) is ushort deadArea)
        {
            session.DeadAreaId = deadArea;
        }
        if (tableRowLookup != null)
        {
            session.VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(tableRowLookup, blob, model & 0xffff);
        }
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
