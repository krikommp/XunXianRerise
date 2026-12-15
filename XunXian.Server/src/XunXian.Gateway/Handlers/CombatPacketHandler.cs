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
    public const int MoneyTemplateId = 0xFFFF;

    private readonly SkillCatalog? skills;
    private readonly TrialCombatEngine? combatEngine;
    private readonly FieldCombatEngine? fieldEngine;
    private readonly OfflineControlPlane? controlPlane;
    private readonly Dictionary<(ulong CharacterId, int SkillId), long> cooldownUntilMs = [];
    private readonly List<GatewayNpcEntity> npcs = [];
    private readonly List<ActiveNpcDot> activeDots = [];
    private int nextActorAutoId;

    internal int AllocateActorId() => checked((ushort)Interlocked.Increment(ref nextActorAutoId));
    private ulong nextDropItemId = 9000000000UL;
    private int drawSeed = 1;

    private sealed class ActiveNpcDot(
        GatewayNpcEntity npc,
        ushort group,
        ushort serial,
        int damagePerTick,
        double nextTickAt,
        int remainingTicks,
        double intervalSec)
    {
        public GatewayNpcEntity Npc { get; } = npc;
        public ushort Group { get; } = group;
        public ushort Serial { get; } = serial;
        public int DamagePerTick { get; } = damagePerTick;
        public double NextTickAt { get; set; } = nextTickAt;
        public int RemainingTicks { get; set; } = remainingTicks;
        public double IntervalSec { get; } = intervalSec;
    }

    public IReadOnlyList<GatewayNpcEntity> Npcs => npcs;

    public CombatPacketHandler(
        SkillCatalog? skills,
        TrialCombatEngine? combatEngine = null,
        FieldCombatEngine? fieldEngine = null,
        OfflineControlPlane? controlPlane = null)
    {
        this.skills = skills;
        this.combatEngine = combatEngine;
        this.fieldEngine = fieldEngine;
        this.controlPlane = controlPlane;
    }

    public GatewayNpcEntity SpawnNpc(
        int sceneId,
        SentryProfile profile,
        Vec3F position,
        string name,
        ulong navId = 1,
        int? dropTableId = null,
        double respawnSeconds = 5.0)
    {
        int objectId = AllocateActorId();
        var actor = new SentryActor(objectId, profile, position);
        var entity = new GatewayNpcEntity(actor, sceneId, name, navId, dropTableId, respawnSeconds);
        npcs.Add(entity);
        return entity;
    }

    public IReadOnlyList<GatewayNpcEntity> GetNpcsInScene(int sceneId) =>
        npcs.Where(n => n.SceneId == sceneId).ToArray();

    internal void SyncNpcSight(GatewayPeerSession peer, double radius, List<OutboundDelivery> deliveries)
    {
        if (!peer.InWorld || !peer.OriginalClient) return;
        var visible = npcs.Where(npc => npc.SceneId == peer.SceneId && !npc.CorpseRemoved &&
            (npc.Actor.IsAlive || peer.VisibleNpcs.Contains(npc.ObjectId)) &&
            Vec3F.DistanceXZ(peer.Position, npc.Position) <= radius).ToArray();
        var ids = visible.Select(npc => npc.ObjectId).ToHashSet();
        foreach (int removed in peer.VisibleNpcs.Except(ids))
            deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)removed)));
        foreach (var npc in visible.Where(npc => !peer.VisibleNpcs.Contains(npc.ObjectId)))
        {
            var packet = GatewayWorldEntry.EncodeNpcCreate((ushort)npc.ObjectId,
                (ushort)npc.TemplateId, (byte)npc.Level, (npc.Position.X, npc.Position.Y, npc.Position.Z), npc.NavId, npc.Name,
                healthRatio: (int)Math.Ceiling(npc.Actor.Health * 100.0 / Math.Max(1, npc.Actor.MaxHealth)));
            TraceNpcCreate(peer, npc, packet);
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
        var deliveries = new List<OutboundDelivery>();
        var skillCmd = NativeAppCodecs.DecodeWorldSkillTask(body);
        if (session.OriginalClient && onlineSkills != null)
            return BeginOnlineCast(session, skillCmd, allPeers, sightRadius);
        SkillDefinition? skillDef = null;
        skills?.TryGetDefinition(196, skillCmd.SkillId, out skillDef);

        int manaCost = 0;
        int baseDamage = 0;
        int cooldownSeconds = 0;
        ushort cooldownGroup = skillCmd.SkillId;
        long nowMs = Environment.TickCount64;
        double nowSec = nowMs / 1000.0;

        if (combatEngine != null && combatEngine.Skills.TryGetValue(skillCmd.SkillId, out var trialSkill))
        {
            var cdKey = (session.CharacterId, skillCmd.SkillId);
            if (cooldownUntilMs.TryGetValue(cdKey, out long readyAt) && nowMs < readyAt)
            {
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeFightStatus((ushort)session.AutoId, false)));
                return deliveries;
            }
            if (session.CombatHealth <= 0 || session.CombatMana < trialSkill.ResourceCost)
            {
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeFightStatus((ushort)session.AutoId, false)));
                return deliveries;
            }
            manaCost = trialSkill.ResourceCost;
            baseDamage = trialSkill.BaseAmount;
            cooldownSeconds = trialSkill.CooldownSeconds;
            if (cooldownSeconds > 0)
            {
                cooldownUntilMs[cdKey] = nowMs + (cooldownSeconds * 1000L);
            }
        }
        else if (skillDef != null)
        {
            baseDamage = 22;
        }

        if (session.CombatHealth <= 0)
        {
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeFightStatus((ushort)session.AutoId, false)));
            return deliveries;
        }

        session.LastCombatMs = nowMs;

        if (manaCost > 0)
        {
            session.CombatMana -= manaCost;
            if (session.OriginalClient)
            {
                PersistPlayerAttributes(session, new Dictionary<int, int>
                {
                    [PlayerAttributeIds.Mana] = session.CombatMana,
                });
            }
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Mana, session.CombatMana)));
        }

        if (session.OriginalClient && cooldownSeconds > 0)
        {
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCooldown(true, cooldownGroup, (uint)cooldownSeconds, (uint)cooldownSeconds)));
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

        // Self-buff career skills (4028 fire cover, 2025 luosha buff)
        if (skillCmd.SkillId is 4028 or 2025)
        {
            ushort group = skillCmd.SkillId == 4028 ? (ushort)6002 : (ushort)1548;
            int durSec = skillCmd.SkillId == 4028 ? 60 : 600;
            ushort serial = session.NextStateSerial++;
            session.ActiveStates[serial] = (group, nowSec + durSec);
            var statePkt = GatewayWorldEntry.EncodeSwordState((ushort)session.AutoId, group, serial, remove: false, duration: durSec);
            deliveries.Add(new OutboundDelivery(session, 0, statePkt));
            foreach (int nearbyAutoId in query.NearbyPlayers.Keys)
            {
                if (byAutoId.TryGetValue(nearbyAutoId, out var nearbyPeer))
                {
                    deliveries.Add(new OutboundDelivery(nearbyPeer, 0, statePkt));
                }
            }
        }

        if (baseDamage > 0 && skillCmd.TargetId != 0)
        {
            if (byAutoId.TryGetValue(skillCmd.TargetId, out var targetPeer))
            {
                int targetHp = targetPeer.CombatHealth;
                int appliedDamage = ResolvePlayerDamage(skillCmd.SkillId, baseDamage, session.Appearance.Level, targetPeer.Appearance.Level, ref targetHp,
                    new Dictionary<int, (int, double)>(), new Dictionary<int, (int, double)>());
                targetPeer.CombatHealth = targetHp;
                targetPeer.LastCombatMs = nowMs;
                var hpPacket = GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, targetPeer.CombatHealth);
                var fightPacket = GatewayWorldEntry.EncodeFightStatus((ushort)targetPeer.AutoId, true);
                deliveries.Add(new OutboundDelivery(session, 0, hpPacket));
                deliveries.Add(new OutboundDelivery(targetPeer, 0, hpPacket));
                deliveries.Add(new OutboundDelivery(targetPeer, 0, fightPacket));
                if (session.OriginalClient && appliedDamage > 0)
                {
                    deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCombatValue((ushort)targetPeer.AutoId, (uint)appliedDamage, 5)));
                }
            }
            else
            {
                var targetNpc = npcs.FirstOrDefault(n => n.SceneId == session.SceneId && n.ObjectId == skillCmd.TargetId && n.Actor.IsAlive);
                if (targetNpc != null)
                {
                    int targetHp = targetNpc.Actor.Health;
                    int appliedDamage = ResolvePlayerDamage(skillCmd.SkillId, baseDamage, session.Appearance.Level, targetNpc.Level, ref targetHp,
                        new Dictionary<int, (int, double)>(), targetNpc.Actor.Effects);
                    if (fieldEngine != null)
                    {
                        fieldEngine.OnDamaged(targetNpc.Actor, session.AutoId, appliedDamage, appliedDamage, percentageThreat: false);
                    }
                    else
                    {
                        targetNpc.Actor.FirstAttackerId ??= session.AutoId;
                        targetNpc.Actor.Health = Math.Max(0, targetNpc.Actor.Health - appliedDamage);
                        CombatRules.ChangeThreat(targetNpc.Actor.ThreatTargets, session.AutoId, appliedDamage, percentage: false, scenePlayers: true);
                    }

                    int ratio = targetNpc.Actor.Health <= 0
                        ? 0
                        : Math.Clamp((int)Math.Ceiling(targetNpc.Actor.Health * 100.0 / Math.Max(1, targetNpc.Actor.MaxHealth)), 1, 100);

                    var viewers = new List<GatewayPeerSession> { session };
                    foreach (int nearbyAutoId in query.NearbyPlayers.Keys)
                    {
                        if (byAutoId.TryGetValue(nearbyAutoId, out var nearbyPeer)) viewers.Add(nearbyPeer);
                    }

                    var ratioPkt = GatewayWorldEntry.EncodeHealthRatio((ushort)targetNpc.ObjectId, (ushort)ratio);
                    var dmgPkt = GatewayWorldEntry.EncodeCombatValue((ushort)targetNpc.ObjectId, (uint)appliedDamage, 5);
                    foreach (var v in viewers)
                    {
                        deliveries.Add(new OutboundDelivery(v, 0, ratioPkt));
                        deliveries.Add(new OutboundDelivery(v, 0, dmgPkt));
                    }

                    if (targetNpc.Actor.Health <= 0)
                    {
                        HandleNpcDeath(targetNpc, nowSec, viewers, deliveries);
                    }
                    else if (skillCmd.SkillId is 5009 or 4012)
                    {
                        ushort stateGroup = skillCmd.SkillId == 5009 ? (ushort)8110 : (ushort)18271;
                        int durSec = skillCmd.SkillId == 5009 ? 3 : 3;
                        ushort serial = session.NextStateSerial++;
                        targetNpc.Actor.Effects[stateGroup] = (serial, nowSec + durSec);
                        var statePkt = GatewayWorldEntry.EncodeSwordState((ushort)targetNpc.ObjectId, stateGroup, serial, remove: false, duration: durSec);
                        foreach (var v in viewers) deliveries.Add(new OutboundDelivery(v, 0, statePkt));
                        if (skillCmd.SkillId == 5009)
                        {
                            activeDots.Add(new ActiveNpcDot(targetNpc, stateGroup, serial, 10, nowSec + 1.0, 3, 1.0));
                        }
                    }
                }
            }
        }

        return deliveries;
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
        var npc = npcs.FirstOrDefault(n => n.SceneId == session.SceneId && n.ObjectId == targetId && !n.Actor.IsAlive && !n.CorpseRemoved);
        if (npc == null) return [];

        if (npc.PendingDrops.Count > 0)
        {
            session.OpenLootTargetId = targetId;
            return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeLootDialog(targetId))];
        }

        npc.CorpseRemoved = true;
        session.VisibleNpcs.Remove(targetId);
        return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeCharacterOutOfSight(targetId))];
    }

    public IReadOnlyList<OutboundDelivery> HandleLootTakeAll(
        GatewayPeerSession session,
        IReadOnlyCollection<GatewayPeerSession> allPeers)
    {
        ushort targetId = session.OpenLootTargetId;
        if (targetId == 0) return [];
        var npc = npcs.FirstOrDefault(n => n.SceneId == session.SceneId && n.ObjectId == targetId && !n.Actor.IsAlive && !n.CorpseRemoved);
        if (npc == null) return [];

        var deliveries = new List<OutboundDelivery>();
        var save = ReadPlayerSave(session);
        var attrs = save != null ? PlayerAttributes.Read(save) : new Dictionary<int, int>();
        int money = attrs.GetValueOrDefault(35, 0);
        int moneyDelta = 0;
        var addedUnits = new List<InventoryUnit>();

        if (save != null)
        {
            var (units, _) = SavedInventory.Read(save);
            var occupied = units.Values.Select(u => (int)u.Position).ToHashSet();

            foreach (var (slot, templateId, quantity) in npc.PendingDrops)
            {
                if (templateId == MoneyTemplateId)
                {
                    moneyDelta += quantity;
                }
                else
                {
                    int freePos = Enumerable.Range(200, 30).FirstOrDefault(p => !occupied.Contains(p), -1);
                    if (freePos >= 0)
                    {
                        occupied.Add(freePos);
                        ulong itemId = Interlocked.Increment(ref nextDropItemId);
                        addedUnits.Add(InventoryUnit.Create(
                            (ushort)templateId,
                            itemId,
                            (ushort)freePos,
                            0,
                            0,
                            (ushort)Math.Clamp(quantity, 1, ushort.MaxValue),
                            0,
                            (uint)DateTimeOffset.UtcNow.ToUnixTimeSeconds()));
                    }
                }
            }

            byte[] updated = save;
            if (moneyDelta > 0)
            {
                money += moneyDelta;
                updated = SavedPlayerState.UpdateAttributes(updated, new Dictionary<int, int> { [35] = money });
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(35, money)));
            }
            if (addedUnits.Count > 0)
            {
                updated = SavedInventory.Update(updated, [], added: addedUnits);
            }
            if (!ReferenceEquals(updated, save))
            {
                WritePlayerSave(session, updated);
            }
        }

        foreach (var (slot, _, _) in npc.PendingDrops)
        {
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeDropSlot(targetId, slot, 0, 0)));
        }

        npc.PendingDrops.Clear();
        npc.CorpseRemoved = true;
        session.OpenLootTargetId = 0;

        byte[] removeCorpse = [0x71, 0x80, (byte)(targetId & 0xff), (byte)(targetId >> 8), 2];
        foreach (var peer in allPeers.Where(p => p.InWorld && p.SceneId == session.SceneId && p.HandshakeState == PeerHandshakeState.Established))
        {
            if (!peer.OriginalClient || peer.VisibleNpcs.Remove(targetId))
                deliveries.Add(new OutboundDelivery(peer, 0, removeCorpse));
        }

        return deliveries;
    }

    public IReadOnlyList<OutboundDelivery> HandleReviveAtPortal(GatewayPeerSession session)
    {
        if (session.CombatHealth > 0 && session.DeadAreaId == 0) return [];

        var portal = session.SceneId == 133
            ? new Vec3F(660.33f, 348.608f, 463.841f)
            : session.SceneId == 80
                ? new Vec3F(2411.43f, 14.0f, 1292.02f)
                : new Vec3F(0f, 0f, 0f);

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
        session.Position = portal;
        session.AreaId = navigationId;
        if (session.ActiveScene is { } activeScene && session.SceneMember is { } member)
            activeScene.Move(member, activeScene.Revision(member), session.NextOperationId++, portal.X, portal.Y, portal.Z);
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
                    id => byAutoId.TryGetValue(id, out var p) && p.SceneId == npc.SceneId && p.CombatHealth > 0 ? p.Position : null,
                    nowSec,
                    NextDraw);

                if (step.State == "cast" && step.SelectedTargetId.HasValue && step.SelectedSkillId.HasValue &&
                    byAutoId.TryGetValue(step.SelectedTargetId.Value, out var targetPeer) && targetPeer.CombatHealth > 0)
                {
                    if (onlineSkills != null && targetPeer.OriginalClient)
                    {
                        BeginNpcCast(npc, targetPeer, step.SelectedSkillId.Value, nowSec, sightRadius, peersInWorld, deliveries);
                        continue;
                    }
                    int dmg = Math.Max(1, npc.Actor.Profile.BaseAttack);
                    targetPeer.CombatHealth = Math.Max(0, targetPeer.CombatHealth - dmg);
                    targetPeer.LastCombatMs = nowMs;

                    var castPkt = GatewayWorldEntry.EncodeSkillStart(
                        (ushort)npc.ObjectId,
                        (ushort)step.SelectedSkillId.Value,
                        (ushort)targetPeer.AutoId,
                        0,
                        (uint)(nowMs & 0xffffffff),
                        0,
                        targetPeer.Position.X,
                        targetPeer.Position.Z,
                        npc.NavId);
                    var dmgPkt = GatewayWorldEntry.EncodeCombatValue((ushort)targetPeer.AutoId, (uint)dmg, 3);
                    var hpPkt = GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, targetPeer.CombatHealth);

                    deliveries.Add(new OutboundDelivery(targetPeer, 0, castPkt));
                    deliveries.Add(new OutboundDelivery(targetPeer, 0, dmgPkt));
                    deliveries.Add(new OutboundDelivery(targetPeer, 0, hpPkt));

                    if (targetPeer.CombatHealth <= 0)
                    {
                        targetPeer.DeadAreaId = (ushort)(targetPeer.SceneId == 133 ? 243 : 2);
                        var save = ReadPlayerSave(targetPeer);
                        if (save != null)
                        {
                            var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int>
                            {
                                [PlayerAttributeIds.Health] = 0,
                            });
                            updated = SaveDelta.Append(updated, SaveWriter.Scalars(new Dictionary<int, object>
                            {
                                [30] = targetPeer.DeadAreaId,
                            }));
                            WritePlayerSave(targetPeer, updated);
                        }
                        npc.Actor.ThreatTargets.Remove(targetPeer.AutoId);
                        deliveries.Add(new OutboundDelivery(targetPeer, 0, GatewayWorldEntry.EncodeCharacterDeath((ushort)targetPeer.AutoId)));
                    }
                }
            }
            else if (fieldEngine != null && npc.Actor.DeadUntil.HasValue && nowSec >= npc.Actor.DeadUntil.Value)
            {
                npcCasts.Remove(npc);
                int oldId = npc.ObjectId;
                bool sendOldRemove = !npc.CorpseRemoved;
                int newId = AllocateActorId();
                npc.Actor = new SentryActor(newId, npc.Actor.Profile, npc.Actor.SpawnPosition, npc.Actor.Generation + 1);
                npc.PendingDrops.Clear();
                npc.CorpseRemoved = false;

                var scenePeers = peersInWorld.Where(p => p.SceneId == npc.SceneId && !p.OriginalClient).ToArray();
                byte[] removeOld = [0x71, 0x80, (byte)(oldId & 0xff), (byte)(oldId >> 8), 2];
                var createPkt = GatewayWorldEntry.EncodeNpcCreate(
                    (ushort)npc.ObjectId,
                    (ushort)npc.TemplateId,
                    (byte)npc.Level,
                    (npc.Position.X, npc.Position.Y, npc.Position.Z),
                    npc.NavId,
                    npc.Name);
                var followupPkt = GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)npc.ObjectId);
                foreach (var p in scenePeers)
                {
                    if (sendOldRemove) deliveries.Add(new OutboundDelivery(p, 0, removeOld));
                    deliveries.Add(new OutboundDelivery(p, 0, createPkt));
                    deliveries.Add(new OutboundDelivery(p, 0, followupPkt));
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
                    npc.SceneId == peer.SceneId && npc.Actor.IsAlive && npc.Actor.ThreatTargets.ContainsKey(peer.AutoId)));
                if (fighting != peer.InFight)
                {
                    peer.InFight = fighting;
                    var status = GatewayWorldEntry.EncodeFightStatus((ushort)peer.AutoId, fighting);
                    foreach (var viewer in Viewers(peer, peersInWorld, sightRadius)) deliveries.Add(new(viewer, 0, status));
                }
                PollNaturalRecovery(peer, peersInWorld, nowSec, sightRadius, deliveries);
            }
            PollRage(peer, peersInWorld, nowSec, nowMs, deliveries);
        }

        // Out-of-combat HP/MP recovery for OriginalClient peers
        foreach (var peer in peersInWorld)
        {
            if (onlineSkills != null || !peer.OriginalClient || peer.CombatHealth <= 0 || peer.DeadAreaId != 0) continue;
            if (nowMs - peer.LastCombatMs < 2000 || nowMs - peer.LastRecoveryMs < 2000) continue;
            if (peer.CombatHealth >= peer.MaxHealth && peer.CombatMana >= peer.MaxMana) continue;

            peer.LastRecoveryMs = nowMs;
            var updates = new Dictionary<int, int>();
            if (peer.CombatHealth < peer.MaxHealth)
            {
                peer.CombatHealth = Math.Min(peer.MaxHealth, peer.CombatHealth + 12);
                updates[PlayerAttributeIds.Health] = peer.CombatHealth;
                deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, peer.CombatHealth)));
            }
            if (peer.CombatMana < peer.MaxMana)
            {
                peer.CombatMana = Math.Min(peer.MaxMana, peer.CombatMana + 13);
                updates[PlayerAttributeIds.Mana] = peer.CombatMana;
                deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Mana, peer.CombatMana)));
            }
            if (updates.Count > 0)
            {
                PersistPlayerAttributes(peer, updates);
            }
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

        // Step periodic DoT ticks on NPCs
        for (int i = activeDots.Count - 1; i >= 0; i--)
        {
            var dot = activeDots[i];
            if (!dot.Npc.Actor.IsAlive)
            {
                activeDots.RemoveAt(i);
                continue;
            }
            if (nowSec < dot.NextTickAt) continue;

            dot.NextTickAt += dot.IntervalSec;
            dot.RemainingTicks--;
            dot.Npc.Actor.Health = Math.Max(0, dot.Npc.Actor.Health - dot.DamagePerTick);

            var scenePeers = peersInWorld.Where(p => p.SceneId == dot.Npc.SceneId).ToList();
            int ratio = dot.Npc.Actor.Health <= 0
                ? 0
                : Math.Clamp((int)Math.Ceiling(dot.Npc.Actor.Health * 100.0 / Math.Max(1, dot.Npc.Actor.MaxHealth)), 1, 100);
            var ratioPkt = GatewayWorldEntry.EncodeHealthRatio((ushort)dot.Npc.ObjectId, (ushort)ratio);
            var dmgPkt = GatewayWorldEntry.EncodeCombatValue((ushort)dot.Npc.ObjectId, (uint)dot.DamagePerTick, 6);
            foreach (var p in scenePeers)
            {
                deliveries.Add(new OutboundDelivery(p, 0, ratioPkt));
                deliveries.Add(new OutboundDelivery(p, 0, dmgPkt));
            }

            if (dot.Npc.Actor.Health <= 0)
            {
                HandleNpcDeath(dot.Npc, nowSec, scenePeers, deliveries);
                activeDots.RemoveAt(i);
            }
            else if (dot.RemainingTicks <= 0)
            {
                dot.Npc.Actor.Effects.Remove(dot.Group);
                var removePkt = GatewayWorldEntry.EncodeSwordState((ushort)dot.Npc.ObjectId, dot.Group, dot.Serial, remove: true);
                foreach (var p in scenePeers) deliveries.Add(new OutboundDelivery(p, 0, removePkt));
                activeDots.RemoveAt(i);
            }
        }

        return deliveries;
    }

    private void HandleNpcDeath(
        GatewayNpcEntity npc,
        double nowSec,
        List<GatewayPeerSession> viewers,
        List<OutboundDelivery> deliveries)
    {
        IReadOnlyList<(int TemplateId, int Quantity)> drops = [];
        if (fieldEngine != null)
        {
            var death = fieldEngine.OnDeath(npc.Actor, nowSec, npc.RespawnSeconds, NextDraw, npc.DropTableId);
            drops = death.Drops;
        }
        else
        {
            npc.Actor.Health = 0;
            npc.Actor.DeadUntil = nowSec + npc.RespawnSeconds;
            npc.Actor.ThreatTargets.Clear();
        }

        if (drops.Count == 0 && !npc.DropTableId.HasValue)
        {
            drops = [(MoneyTemplateId, 10)];
        }

        npc.PendingDrops.Clear();
        npc.CorpseRemoved = false;
        byte slot = 0;
        foreach (var (tpl, qty) in drops)
        {
            if (qty <= 0) continue;
            npc.PendingDrops.Add((slot++, tpl, qty));
        }

        var fightOff = GatewayWorldEntry.EncodeFightStatus((ushort)npc.ObjectId, false);
        var untarget = GatewayWorldEntry.EncodeUntarget((ushort)npc.ObjectId, 0);
        var corpse = GatewayWorldEntry.EncodeCharacterDeath((ushort)npc.ObjectId);
        foreach (var v in viewers)
        {
            deliveries.Add(new OutboundDelivery(v, 0, fightOff));
            deliveries.Add(new OutboundDelivery(v, 0, untarget));
            deliveries.Add(new OutboundDelivery(v, 0, corpse));
            foreach (var (dSlot, dTpl, dQty) in npc.PendingDrops)
            {
                deliveries.Add(new OutboundDelivery(v, 0, GatewayWorldEntry.EncodeDropSlot((ushort)npc.ObjectId, dSlot, (uint)dQty, (ushort)dTpl)));
            }
        }
    }

    private int ResolvePlayerDamage(
        int skillId,
        int baseDamage,
        int casterLevel,
        int targetLevel,
        ref int targetHp,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> casterEffects,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> targetEffects)
    {
        if (combatEngine != null && combatEngine.Skills.ContainsKey(skillId))
        {
            var impact = new TrialImpact(0, 0, skillId, 0);
            var res = combatEngine.ResolveImpact(impact, 0, casterLevel, 0, targetLevel, ref targetHp, casterEffects, targetEffects);
            if (!res.Rejected) return res.HealthLost;
        }
        int lost = Math.Min(targetHp, Math.Max(0, baseDamage));
        targetHp -= lost;
        return lost;
    }

    private int NextDraw(int maxExclusive)
    {
        if (maxExclusive <= 1) return 0;
        drawSeed = unchecked(drawSeed * 1103515245 + 12345);
        return (int)((uint)(drawSeed >> 16) % (uint)maxExclusive);
    }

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
        double now, long nowMs, List<OutboundDelivery> deliveries)
    {
        if (!peer.OriginalClient || peer.CombatHealth <= 0 || peer.Appearance.Career is not (1 or 2)) return;
        ushort actor = (ushort)peer.AutoId;
        bool fighting = onlineSkills != null ? peer.InFight : nowMs - peer.LastCombatMs < 2000 || npcs.Any(npc => npc.SceneId == peer.SceneId &&
            npc.Actor.IsAlive && npc.Actor.ThreatTargets.ContainsKey(peer.AutoId));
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
                foreach (var viewer in peers.Where(viewer => viewer.SceneId == peer.SceneId))
                    deliveries.Add(new(viewer, 0, ratio));
            return true;
        });
    }

    private byte[]? ReadPlayerSave(GatewayPeerSession session) =>
        controlPlane?.ReadSave(session.CharacterId.ToString());

    private void WritePlayerSave(GatewayPeerSession session, byte[] updated)
    {
        if (controlPlane == null) return;
        controlPlane.WriteSave(session.CharacterId.ToString(), updated);
        session.HasCombatSaveUpdates = true;
    }

    private void PersistPlayerAttributes(GatewayPeerSession session, IReadOnlyDictionary<int, int> updates)
    {
        var save = ReadPlayerSave(session);
        if (save == null) return;
        WritePlayerSave(session, SavedPlayerState.UpdateAttributes(save, updates));
    }
}
