using System.Buffers.Binary;
using Server;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Gateway.Handlers;

public sealed partial class CombatPacketHandler
{

    private readonly FieldCombatEngine? fieldEngine;
    private readonly OfflineControlPlane controlPlane;
    private readonly Dictionary<(ulong CharacterId, int SkillId), long> cooldownUntilMs = [];
    public OnlineWorld World { get; } = new();
    private IReadOnlyList<OnlineNpc> npcs => World.Npcs;
    public CombatPacketHandler(
        FieldCombatEngine? fieldEngine,
        OfflineControlPlane controlPlane)
    {
        this.fieldEngine = fieldEngine;
        this.controlPlane = controlPlane;
    }

    internal void SyncNpcSight(GatewayPeerSession peer, double radius, List<OutboundDelivery> deliveries)
    {
        if (!peer.InWorld) return;
        var visible = npcs.Where(npc => npc.SceneId == peer.SceneId && npc.Line == peer.GzsIndex && !npc.CorpseRemoved &&
            (npc.Alive || peer.VisibleNpcs.Contains(npc.ObjectId)) &&
            Vec3F.DistanceXZ(peer.Position, npc.Position) <= radius).ToArray();
        foreach (var npc in visible) npc.Observers.Add(peer.AutoId);
        var ids = visible.Select(npc => npc.ObjectId).ToHashSet();
        foreach (int removed in peer.VisibleNpcs.Except(ids))
        {
            npcs.FirstOrDefault(n => n.ObjectId == removed)?.Observers.Remove(peer.AutoId);
            deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)removed)));
        }
        foreach (var npc in visible.Where(npc => !peer.VisibleNpcs.Contains(npc.ObjectId)))
        {
            var packet = GatewayWorldEntry.EncodeNpcCreate((ushort)npc.ObjectId,
                (ushort)npc.TemplateId, (byte)npc.Level, (npc.Position.X, npc.Position.Y, npc.Position.Z), npc.NavId, npc.Name,
                healthRatio: npc.Attackable ? (int)Math.Ceiling(npc.Actor.Health * 100.0 / npc.Actor.MaxHealth) : 100,
                manaRatio: npc.Spawn?.Definition.ManaRatio ?? 0, yaw: (ushort)(npc.Spawn?.PortalYaw ?? 0));
            deliveries.Add(new(peer, 0, packet));
            deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)npc.ObjectId)));
        }
        peer.VisibleNpcs.Clear();
        peer.VisibleNpcs.UnionWith(ids);
    }

    public IReadOnlyList<OutboundDelivery> HandleSkillCast(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        return BeginOnlineCast(session, NativeAppCodecs.DecodeWorldSkillTask(body), allPeers, sightRadius);
    }

    public IReadOnlyList<OutboundDelivery> HandleCancelState(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        if (body.Length < 4) return [];
        ushort serial = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        if (!session.ActiveStates.Remove(serial, out var state)) return [];
        return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeSwordState((ushort)session.AutoId, state.Group, serial, remove: true))];
    }

    public IReadOnlyList<OutboundDelivery> HandleLootInteract(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        if (body.Length < 4) return [];
        ushort targetId = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        if (session.CombatHealth <= 0 || ReadPlayerSave(session) is not {} save ||
            World.OpenLoot(session, targetId, save) == null) return [];
        session.OpenLootTargetId = targetId;
        return [new(session, 0, GatewayWorldEntry.EncodeLootDialog(targetId))];
    }

    public IReadOnlyList<OutboundDelivery> HandleLootTakeAll(GatewayPeerSession session)
    {
        if (session.CombatHealth <= 0 || session.OpenLootTargetId == 0 || ReadPlayerSave(session) is not {} save) return [];
        var target = session.OpenLootTargetId;
        session.OpenLootTargetId = 0;
        try
        {
            var packets = World.Collect(session, target, save, blob => WritePlayerSave(session, blob), Environment.TickCount64 / 1000d);
            return packets.Select(packet => new OutboundDelivery(session, 0, packet)).ToArray();
        }
        catch (InvalidDataException) { return []; }
    }

    public IReadOnlyList<OutboundDelivery> HandleReviveAtPortal(GatewayPeerSession session)
    {
        if (session.CombatHealth > 0 && session.DeadAreaId == 0) return [];

        if (World.Maps is not {} maps) return [];
        var portal = maps.StartPosition(session.SceneId);

        ulong navigationId = 1;
        if (session.Navigation is { } navigation)
        {
            var landing = navigation.ResolveEntry(new RefreshMarker("revival", portal.X, portal.Y, portal.Z, "0"));
            if (landing == null) return [];
            portal = new Vec3F((float)landing.Point.X, (float)landing.Height, (float)landing.Point.Z);
            navigationId = landing.NavigationId;
        }

        session.CombatHealth = Math.Max(1, session.MaxHealth / 5);
        session.CombatMana = session.MaxMana / 5;
        session.Stamina = Math.Max(1, session.MaxStamina / 5);
        session.DeadAreaId = 0;
        session.MoveTo(portal, navigationId);
        session.LastCombatMs = Environment.TickCount64;

        var save = ReadPlayerSave(session);
        if (save != null)
        {
            var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int>
            {
                [PlayerAttributeIds.Health] = session.CombatHealth,
                [PlayerAttributeIds.Mana] = session.CombatMana,
                [10] = session.Stamina,
                [34] = 1,
            });
            updated = SaveDelta.Append(updated, SaveWriter.Scalars(new Dictionary<int, object>
            {
                [1] = portal.X,
                [2] = portal.Y,
                [3] = portal.Z,
                [30] = (ushort)0,
            }));
            WritePlayerSave(session, updated);
        }

        return
        [
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeRevivalMove((ushort)session.AutoId, portal.X, portal.Y, portal.Z, navigationId)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeRevivalClear((ushort)session.AutoId)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, session.CombatHealth)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Mana, session.CombatMana)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(10, session.Stamina)),
        ];
    }

    public IReadOnlyList<OutboundDelivery> TickWorldCombat(
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double nowSec, double sightRadius = 60)
    {
        var deliveries = new List<OutboundDelivery>();
        long nowMs = Environment.TickCount64;
        var peersInWorld = allPeers
            .Where(p => p.InWorld && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var byAutoId = peersInWorld.ToDictionary(p => p.AutoId);
        World.Tick(nowSec, (scene, line) => peersInWorld.Where(p => p.SceneId == scene && p.GzsIndex == line)
            .Select(p => new NpcFreePosition(p.Position.X, p.Position.Z)));
        PollNpcProjectiles(nowSec, sightRadius, peersInWorld, deliveries);

        foreach (var npc in npcs.ToArray())
        {
            if (npc.Actor.IsAlive)
            {
                if (npcCasts.TryGetValue(npc, out var activeCast))
                {
                    AdvanceNpcCast(npc, activeCast, nowSec, sightRadius, peersInWorld, deliveries);
                    continue;
                }
                if (fieldEngine == null || npc.Actor.ThreatTargets.Count == 0) continue;
                var step = fieldEngine.StepAi(
                    npc.Actor,
                    id => byAutoId.TryGetValue(id, out var p) && p.SceneId == npc.SceneId && p.GzsIndex == npc.Line && p.CombatHealth > 0 ? p.Position : null,
                    nowSec,
                    NextDraw);

                if (step.State == "cast" && step.SelectedTargetId.HasValue && step.SelectedSkillId.HasValue &&
                    byAutoId.TryGetValue(step.SelectedTargetId.Value, out var targetPeer) && targetPeer.CombatHealth > 0)
                {
                    if (onlineSkills != null)
                    {
                        BeginNpcCast(npc, targetPeer, step.SelectedSkillId.Value, nowSec, sightRadius, peersInWorld, deliveries);
                        continue;
                    }
                }
            }
        }

        foreach (var peer in peersInWorld)
        {
            SyncNpcSight(peer, sightRadius, deliveries);
            AdvanceOnlineSkills(peer, peersInWorld, nowSec, deliveries);
            if (onlineSkills != null && peer.OriginalClient)
            {
                bool fighting = peer.CombatHealth > 0 && (nowMs - peer.LastCombatMs < 2000 || npcs.Any(npc =>
                    npc.SceneId == peer.SceneId && npc.Line == peer.GzsIndex && npc.Actor.IsAlive && npc.Actor.ThreatTargets.ContainsKey(peer.AutoId)));
                if (fighting != peer.InFight)
                {
                    peer.InFight = fighting;
                    var status = GatewayWorldEntry.EncodeFightStatus((ushort)peer.AutoId, fighting);
                    foreach (var viewer in Viewers(peer, peersInWorld, sightRadius)) deliveries.Add(new(viewer, 0, status));
                }
                PollNaturalRecovery(peer, peersInWorld, nowSec, sightRadius, deliveries);
            }
            PollRage(peer, peersInWorld, nowSec, sightRadius, deliveries);
        }

        // Expire self-buff states
        foreach (var peer in peersInWorld)
        {
            foreach (var kv in peer.ActiveStates.ToArray())
            {
                if (nowSec >= kv.Value.ExpiresAt)
                {
                    peer.ActiveStates.Remove(kv.Key);
                    deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeSwordState((ushort)peer.AutoId, kv.Value.Group, kv.Key, remove: true)));
                }
            }
        }

        return deliveries;
    }

    private void HandleNpcDeath(
        OnlineNpc npc,
        double nowSec,
        List<GatewayPeerSession> viewers,
        List<OutboundDelivery> deliveries)
    {
        npcCasts.Remove(npc);
        npcProjectiles.RemoveAll(p => p.Npc == npc);
        var winner = viewers.FirstOrDefault(v => v.AutoId == npc.Actor.FirstAttackerId)
            ?? viewers.OrderByDescending(v => npc.Actor.ThreatTargets.GetValueOrDefault(v.AutoId))
                .FirstOrDefault(v => npc.Actor.ThreatTargets.ContainsKey(v.AutoId));
        World.Defeat(npc, nowSec, winner, winner == null ? null : ReadPlayerSave(winner));

        var fightOff = GatewayWorldEntry.EncodeFightStatus((ushort)npc.ObjectId, false);
        var untarget = GatewayWorldEntry.EncodeUntarget((ushort)npc.ObjectId, 0);
        var corpse = GatewayWorldEntry.EncodeCharacterDeath((ushort)npc.ObjectId);
        foreach (var v in viewers)
        {
            deliveries.Add(new OutboundDelivery(v, 0, fightOff));
            deliveries.Add(new OutboundDelivery(v, 0, untarget));
            deliveries.Add(new OutboundDelivery(v, 0, corpse));
            if (npc.Owner != v.CharacterId) continue;
            for (int i = 0; i < npc.Drops.Length; i++)
            {
                var item = npc.Drops[i];
                deliveries.Add(new(v, 0, GatewayWorldEntry.EncodeDropSlot((ushort)npc.ObjectId, checked((byte)i),
                    (uint)item.Count, (ushort)item.Template)));
            }
        }
    }

    private static int NextDraw(int maxExclusive) => Random.Shared.Next(maxExclusive);

    private void PollNaturalRecovery(GatewayPeerSession peer, IReadOnlyCollection<GatewayPeerSession> peers,
        double now, double sight, List<OutboundDelivery> deliveries)
    {
        int second = checked((int)(now + peer.AutoId * (WorldClock.StepMs / 1000.0)));
        int previous = peer.RecoverySecond ?? second;
        if (second <= previous || peer.CombatHealth <= 0 || peer.DeadAreaId != 0)
        {
            peer.RecoverySecond = second;
            return;
        }
        if (ReadPlayerSave(peer) is not { } save) return;
        var attributes = PlayerAttributes.Read(save);
        if (!attributes.ContainsKey(4) || !attributes.ContainsKey(5) || !attributes.ContainsKey(6) || !attributes.ContainsKey(PlayerAttributeIds.Career))
        {
            peer.RecoverySecond = second;
            return;
        }
        var recovered = NaturalRecovery.Apply(save, (ushort)peer.AutoId, previous, second, onlineSkills!.Recovery, peer.InFight);
        if (recovered.Changes.Count > 0)
        {
            WritePlayerSave(peer, recovered.Save);
            peer.CombatHealth = recovered.Changes.GetValueOrDefault(PlayerAttributeIds.Health, peer.CombatHealth);
            peer.CombatMana = recovered.Changes.GetValueOrDefault(PlayerAttributeIds.Mana, peer.CombatMana);
            peer.Stamina = recovered.Changes.GetValueOrDefault(10, peer.Stamina);
            foreach (var packet in recovered.Packets)
            {
                if (packet[1] == 0xB6) deliveries.Add(new(peer, 0, packet));
                else foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, 0, packet));
            }
        }
        peer.RecoverySecond = second;
    }

    private void PollRage(GatewayPeerSession peer, IReadOnlyCollection<GatewayPeerSession> peers,
        double now, double sight, List<OutboundDelivery> deliveries)
    {
        if (!peer.OriginalClient || peer.CombatHealth <= 0 || peer.Appearance.Career is not (1 or 2)) return;
        ushort actor = (ushort)peer.AutoId;
        bool fighting = peer.InFight;
        peer.RageClock.Poll(now, actor, peer.Appearance.Career, fighting, double.NegativeInfinity, amount =>
        {
            if (ReadPlayerSave(peer) is not { } save) return true;
            if (RageChange.Apply(save, actor, amount, 2) is not { } change) return false;
            if (change.Attribute != null)
            {
                WritePlayerSave(peer, change.Save);
                deliveries.Add(new(peer, 0, change.Attribute));
            }
            if (change.Broadcast is { } ratio)
                foreach (var viewer in Viewers(peer, peers, sight))
                    deliveries.Add(new(viewer, 0, ratio));
            return true;
        });
    }

    private byte[]? ReadPlayerSave(GatewayPeerSession session) =>
        controlPlane.ReadSave(session.CharacterId.ToString());

    private void WritePlayerSave(GatewayPeerSession session, byte[] updated)
    {
        controlPlane.WriteSave(session.CharacterId.ToString(), updated);
    }

    private void PersistPlayerAttributes(GatewayPeerSession session, IReadOnlyDictionary<int, int> updates)
    {
        var save = ReadPlayerSave(session);
        if (save == null) return;
        WritePlayerSave(session, SavedPlayerState.UpdateAttributes(save, updates));
    }
}
