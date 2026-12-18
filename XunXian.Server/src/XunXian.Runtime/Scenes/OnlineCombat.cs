using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineCombat
{

    private readonly FieldCombatEngine? fieldEngine;
    private readonly OfflineControlPlane controlPlane;
    private readonly Func<double> clock;
    private readonly Func<int, int> draw;
    private readonly Dictionary<(ulong CharacterId, int SkillId), long> cooldownUntilMs = [];
    public OnlineWorld World { get; }
    internal Func<OnlinePlayer, OnlinePlayer, bool>? Hostile { get; set; }
    internal Action<OnlinePlayer, OnlineNpc>? RecordKill { get; set; }
    internal OnlineParties? Parties { get; set; }
    private IReadOnlyList<OnlineNpc> npcs => World.Npcs;
    public OnlineCombat(
        FieldCombatEngine? fieldEngine,
        OfflineControlPlane controlPlane,
        Func<double> clock,
        Func<int, int> draw)
        : this(fieldEngine, controlPlane, clock, draw, new OnlineWorld()) { }

    internal OnlineCombat(FieldCombatEngine? fieldEngine, OfflineControlPlane controlPlane, Func<double> clock,
        Func<int, int> draw, OnlineWorld world)
    {
        World = world;
        this.fieldEngine = fieldEngine;
        this.controlPlane = controlPlane;
        this.clock = clock;
        this.draw = draw;
    }

    internal void SyncNpcSight(OnlinePlayer peer, double radius, List<WorldDelivery> deliveries)
    {
        if (!peer.InWorld) return;
        var (entered, left) = World.SyncSight(peer, radius);
        foreach (int removed in left)
            deliveries.Add(new(peer, new CharacterOutOfSight((ushort)removed)));
        foreach (var npc in entered)
        {
            var packet = new NpcCreate((ushort)npc.ObjectId,
                (ushort)npc.TemplateId, (byte)npc.Level, (npc.Position.X, npc.Position.Y, npc.Position.Z), npc.NavId, npc.Name,
                HealthRatio: npc.Attackable ? (int)Math.Ceiling(npc.Actor.Health * 100.0 / npc.Actor.MaxHealth) : 100,
                ManaRatio: npc.Spawn.Definition.ManaRatio ?? 0, Yaw: (ushort)(npc.Spawn.PortalYaw ?? 0));
            deliveries.Add(new(peer, packet));
            deliveries.Add(new(peer, new CharacterCreateFollowup((ushort)npc.ObjectId)));
        }
    }

    public IReadOnlyList<WorldDelivery> HandleSkillCast(
        OnlinePlayer session,
        CastIntent request,
        IReadOnlyCollection<OnlinePlayer> allPeers,
        double sightRadius)
    {
        return HandleSkillTask(session, new(request.SkillId, request.TargetId, default, 0, default, 0, 0), allPeers, sightRadius);
    }

    public IReadOnlyList<WorldDelivery> HandleSkillTask(OnlinePlayer session, WorldSkillTaskCommand request,
        IReadOnlyCollection<OnlinePlayer> allPeers, double sightRadius) =>
        BeginCompiledCast(session, request, allPeers, sightRadius, clock());

    public IReadOnlyList<WorldDelivery> InterruptPlayerCast(OnlinePlayer session,
        IReadOnlyCollection<OnlinePlayer> allPeers, double sightRadius, bool moving = false)
    {
        session.SkillApproach = null;
        if (session.OnlineCast is not { } cast || (moving && (cast.AllowsMovement || cast.Compiled?.AllowsMovement == true))) return [];
        session.OnlineCast = null;
        return Viewers(session, allPeers, sightRadius)
            .Select(peer => new WorldDelivery(peer, new SkillStop((ushort)session.AutoId, session.Yaw))).ToArray();
    }

    public IReadOnlyList<WorldDelivery> HandleCancelState(OnlinePlayer session, ushort serial)
    {
        if (!session.ActiveStates.Remove(serial, out var state)) return [];
        session.SkillRageStates.Remove(serial);
        session.MarkTimingDirty();
        return [new WorldDelivery(session, new SwordState((ushort)session.AutoId, state.Group, serial, Remove: true))];
    }

    public IReadOnlyList<WorldDelivery> HandleCancelState(
        OnlinePlayer session,
        ushort serial,
        IReadOnlyCollection<OnlinePlayer> allPeers,
        double sightRadius)
    {
        if (!session.ActiveStates.Remove(serial, out var state)) return [];
        session.SkillRageStates.Remove(serial);
        session.MarkTimingDirty();
        var packet = new SwordState((ushort)session.AutoId, state.Group, serial, Remove: true);
        return Viewers(session, allPeers, sightRadius)
            .Select(viewer => new WorldDelivery(viewer, packet))
            .ToArray();
    }

    public IReadOnlyList<WorldDelivery> HandleLootInteract(OnlinePlayer session, ushort targetId)
    {
        if (session.CombatHealth <= 0 || ReadPlayerSave(session) is not {} save ||
            World.OpenLoot(session, targetId, save) == null) return [];
        session.OpenLootTargetId = targetId;
        return [new(session, new LootDialog(targetId))];
    }

    public IReadOnlyList<WorldDelivery> HandleLootTakeAll(OnlinePlayer session)
    {
        if (session.CombatHealth <= 0 || session.OpenLootTargetId == 0 || ReadPlayerState(session) is not {} snapshot) return [];
        var target = session.OpenLootTargetId;
        session.OpenLootTargetId = 0;
        try
        {
            var packets = World.Collect(session, target, controlPlane.Materialize(snapshot),
                blob => WritePlayerSave(snapshot, blob), clock());
            return packets.Select(packet => new WorldDelivery(session, packet)).ToArray();
        }
        catch (InvalidDataException) { return []; }
    }

    public IReadOnlyList<WorldDelivery> HandleReviveAtPortal(OnlinePlayer session)
    {
        if (session.CombatHealth > 0 || World.Maps is not {} maps || session.Navigation is not {} navigation ||
            ReadPlayerState(session) is not {} snapshot) return [];
        var start = maps.StartPosition(session.SceneId);
        var landing = navigation.ResolveEntry(new RefreshMarker("revival", start.X, start.Y, start.Z, "0"));
        if (landing == null) return [];
        var portal = WorldMaps.Position(landing);
        var navigationId = landing.NavigationId;
        var save = controlPlane.Materialize(snapshot);
        if (!session.Revive(portal, navigationId, save, blob => WritePlayerSave(snapshot, blob))) return [];

        return
        [
            new WorldDelivery(session, new RevivalMove((ushort)session.AutoId, portal.X, portal.Y, portal.Z, navigationId)),
            new WorldDelivery(session, new RevivalClear((ushort)session.AutoId)),
            new WorldDelivery(session, new PlayerAttribute(PlayerAttributeIds.Health, session.CombatHealth)),
            new WorldDelivery(session, new PlayerAttribute(PlayerAttributeIds.Mana, session.CombatMana)),
            new WorldDelivery(session, new PlayerAttribute(10, session.Stamina)),
        ];
    }

    public IReadOnlyList<WorldDelivery> TickWorldCombat(
        IReadOnlyCollection<OnlinePlayer> allPeers,
        double nowSec, double sightRadius = 60)
    {
        var deliveries = new List<WorldDelivery>();
        long nowMs = (long)(nowSec * 1000);
        var peersInWorld = allPeers
            .Where(p => p.InWorld)
            .ToArray();
        var byAutoId = peersInWorld.ToDictionary(p => (p.SceneId, p.GzsIndex, p.AutoId));
        World.Tick(nowSec, (scene, line) => peersInWorld.Where(p => p.SceneId == scene && p.GzsIndex == line)
            .Select(p => new NpcFreePosition(p.Position.X, p.Position.Z)));
        foreach (var peer in allPeers.Where(peer => !peer.InWorld))
        {
            peer.OnlineCast = null;
            peer.SkillApproach = null;
            peer.ClearSkillProjectiles();
        }
        SweepNpcCasts();
        PollNpcProjectiles(nowSec, sightRadius, peersInWorld, deliveries);
        PollCompiledUnits(nowSec, peersInWorld, deliveries);

        foreach (var npc in npcs.ToArray())
        {
            if (OnlineParties.ResolveRoll(npc, nowSec) is ulong recipient)
                deliveries.AddRange(NotifyLoot(npc, recipient, peersInWorld));
            if (npc.Summoner is { } owner)
            {
                StepSummon(npc, owner, peersInWorld, nowSec, sightRadius, deliveries);
                continue;
            }
            if (npc.Actor.IsAlive)
            {
                ExpireNpcEffects(npc, nowSec, sightRadius, peersInWorld, deliveries);
                if (AdvanceCompiledNpc(npc, nowSec, sightRadius, peersInWorld, deliveries)) continue;
                if (npcCasts.TryGetValue(npc, out var activeCast))
                {
                    AdvanceNpcCast(npc, activeCast, nowSec, sightRadius, peersInWorld, deliveries);
                    continue;
                }
                npcMotion.TryGetValue(npc.TemplateId, out var motion);
                if (motion != null && StepNpcBeforeAttack(npc, motion, peersInWorld, sightRadius, deliveries)) continue;
                if (fieldEngine == null || npc.Actor.ThreatTargets.Count == 0) continue;
                var step = fieldEngine.StepAi(
                    npc.Actor,
                    id => byAutoId.TryGetValue((npc.SceneId, npc.Line, id), out var p) && p.CombatHealth > 0 ? p.Position : null,
                    nowSec,
                    NextDraw);

                if (step.SelectedTargetId is not int targetId || !byAutoId.TryGetValue((npc.SceneId, npc.Line, targetId), out var targetPeer) ||
                    targetPeer.CombatHealth <= 0) continue;
                if (step.State == "cast" && step.SelectedSkillId is int skill &&
                    BeginNpcCast(npc, targetPeer, skill, nowSec, sightRadius, peersInWorld, deliveries)) continue;
                if (motion != null && step.State is "cast" or "pursue")
                    MoveActor(npc, targetPeer.Position, motion.MetresPerSecond, peersInWorld, sightRadius, deliveries);
            }
        }

        foreach (var peer in peersInWorld)
        {
            SyncNpcSight(peer, sightRadius, deliveries);
            AdvanceOnlineSkills(peer, peersInWorld, sightRadius, nowSec, deliveries);
            if (onlineSkills != null && peer.UsesNativeWorldFeatures)
            {
                bool fighting = peer.CombatHealth > 0 && (nowMs - peer.LastCombatMs < 2000 || World.NpcsInScene(peer.SceneId, peer.GzsIndex)
                    .Any(npc => npc.Actor.IsAlive && npc.Actor.ThreatTargets.ContainsKey(peer.AutoId)));
                if (fighting != peer.InFight)
                {
                    peer.InFight = fighting;
                    var status = new FightStatus((ushort)peer.AutoId, fighting);
                    foreach (var viewer in Viewers(peer, peersInWorld, sightRadius)) deliveries.Add(new(viewer, status));
                }
                PollNaturalRecovery(peer, peersInWorld, nowSec, sightRadius, deliveries);
            }
            PollRage(peer, peersInWorld, nowSec, sightRadius, deliveries);
        }

        // Expire self-buff states
        foreach (var peer in peersInWorld)
        {
            OnlinePlayer[]? viewers = null;
            foreach (var kv in peer.ActiveStates.ToArray())
            {
                if (nowSec >= kv.Value.ExpiresAt)
                {
                    peer.ActiveStates.Remove(kv.Key);
                    peer.SkillRageStates.Remove(kv.Key);
                    peer.MarkTimingDirty();
                    viewers ??= Viewers(peer, peersInWorld, sightRadius).ToArray();
                    var packet = new SwordState((ushort)peer.AutoId, kv.Value.Group, kv.Key, Remove: true);
                    foreach (var viewer in viewers)
                        deliveries.Add(new WorldDelivery(viewer, packet));
                }
            }
        }

        return deliveries;
    }

    private void HandleNpcDeath(
        OnlineNpc npc,
        double nowSec,
        List<OnlinePlayer> viewers,
        List<WorldDelivery> deliveries)
    {
        EndNpcCast(npc);
        EndNpcProjectiles(npc);
        var winner = viewers.FirstOrDefault(v => v.AutoId == npc.Actor.FirstAttackerId)
            ?? viewers.OrderByDescending(v => npc.Actor.ThreatTargets.GetValueOrDefault(v.AutoId))
                .FirstOrDefault(v => npc.Actor.ThreatTargets.ContainsKey(v.AutoId));
        var members = winner == null ? [] : Parties?.Members(winner, npc, viewers) ?? [winner];
        List<OnlinePlayer> eligible = [];
        foreach (var member in members)
        {
            try
            {
                if (ReadPlayerSave(member) is { } save && World.Maps!.WithinLootRange(npc, member, save, reward: true))
                    eligible.Add(member);
            }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or KeyNotFoundException)
            { Console.Error.WriteLine($"Loot eligibility failed for character {member.CharacterId}: {error.Message}"); }
        }
        var roller = eligible.FirstOrDefault();
        World.Defeat(npc, nowSec, roller, roller == null ? null : () => ReadPlayerSave(roller));
        if (winner != null)
        {
            Parties?.AssignInitial(npc, winner, eligible.ToArray(), nowSec);
            Parties?.GrantExperience(npc, members, deliveries);
            try { RecordKill?.Invoke(winner, npc); }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException)
            { Console.Error.WriteLine($"Quest kill progress failed for character {winner.CharacterId}: {error.Message}"); }
        }

        var fightOff = new FightStatus((ushort)npc.ObjectId, false);
        var untarget = new TargetSelection((ushort)npc.ObjectId, 0);
        var corpse = new CharacterDeath((ushort)npc.ObjectId);
        foreach (var v in viewers)
        {
            deliveries.Add(new WorldDelivery(v, fightOff));
            deliveries.Add(new WorldDelivery(v, untarget));
            deliveries.Add(new WorldDelivery(v, corpse));
            if (OnlineParties.MayInspect(npc, v.CharacterId)) deliveries.AddRange(LootSlots(npc, v));
        }
    }

    private IEnumerable<WorldDelivery> LootSlots(OnlineNpc npc, OnlinePlayer player) =>
        npc.Drops.Select((item, slot) => new WorldDelivery(player, new LootSlot((ushort)npc.ObjectId, checked((byte)slot),
            (uint)item.Count, (ushort)item.Template)));

    private IEnumerable<WorldDelivery> NotifyLoot(OnlineNpc npc, ulong recipient, IEnumerable<OnlinePlayer> peers) =>
        peers.Where(peer => peer.CharacterId == recipient && peer.SceneId == npc.SceneId && peer.GzsIndex == npc.Line &&
            peer.VisibleNpcs.Contains(npc.ObjectId)).SelectMany(peer => LootSlots(npc, peer));

    internal IReadOnlyList<WorldDelivery> AssignLoot(OnlinePlayer leader, int corpse, ulong recipient,
        IReadOnlyCollection<OnlinePlayer> peers)
    {
        var npc = World.FindNpc(leader.SceneId, leader.GzsIndex, corpse);
        return npc is { Alive: false } && OnlineParties.Assign(npc, leader.CharacterId, recipient) ? NotifyLoot(npc, recipient, peers).ToArray() : [];
    }

    internal IReadOnlyList<WorldDelivery> RollLoot(OnlinePlayer player, int corpse, IReadOnlyCollection<OnlinePlayer> peers)
    {
        var npc = World.FindNpc(player.SceneId, player.GzsIndex, corpse);
        double now = clock();
        return npc is { Alive: false } && OnlineParties.Roll(npc, player.CharacterId, now, NextDraw) &&
            OnlineParties.ResolveRoll(npc, now) is ulong recipient ? NotifyLoot(npc, recipient, peers).ToArray() : [];
    }

    private int NextDraw(int maxExclusive) => draw(maxExclusive);

    internal CharacterTiming TimingFor(OnlinePlayer player, double time)
    {
        long stamp = (long)(time * 1000);
        var buffs = player.ActiveStates.Where(state => state.Value.ExpiresAt > time).OrderBy(state => state.Key)
            .Select(state =>
            {
                var pulse = player.SkillRageStates.GetValueOrDefault(state.Key);
                return new SavedBuff(state.Key, state.Value.Group, (long)(state.Value.ExpiresAt * 1000),
                    pulse != null && pulse.Next <= pulse.End ? (long)(pulse.Next * 1000) : null,
                    pulse?.Interval ?? 0, pulse?.Amount ?? 0);
            }).ToArray();
        var cooldowns = cooldownUntilMs.Where(entry => entry.Key.CharacterId == player.CharacterId && entry.Value > stamp)
            .OrderBy(entry => entry.Key.SkillId).Select(entry => new SavedCooldown(entry.Key.SkillId, entry.Value)).ToArray();
        return new(buffs, cooldowns);
    }

    internal void RestoreTiming(OnlinePlayer player, CharacterTiming timing, double time)
    {
        long stamp = (long)(time * 1000);
        foreach (var buff in timing.Buffs.Where(buff => buff.Expires > stamp))
        {
            double expires = buff.Expires / 1000d;
            player.ActiveStates[buff.Serial] = (buff.Group, expires);
            if (buff.NextPulse is long pulse)
            {
                double next = pulse / 1000d;
                if (next < time) next += Math.Ceiling((time - next) / buff.Interval) * buff.Interval;
                if (next <= expires) player.SkillRageStates[buff.Serial] = new(buff.Group, next, expires, buff.Interval, buff.Amount);
            }
        }
        foreach (var cooldown in timing.Cooldowns.Where(cooldown => cooldown.Ready > stamp))
            cooldownUntilMs[(player.CharacterId, cooldown.Group)] = cooldown.Ready;
    }

    internal void SyncTiming(OnlinePlayer player, double time, List<WorldDelivery> deliveries)
    {
        if (!player.UsesNativeWorldFeatures) return;
        var states = TimingFor(player, time);
        long now = (long)(time * 1000);
        foreach (var buff in states.Buffs)
        {
            int remaining = (int)Math.Min(int.MaxValue, (buff.Expires - now + 999) / 1000);
            deliveries.Add(new(player, new SwordState((ushort)player.AutoId, buff.Group, buff.Serial, Remove: false, remaining)));
        }
        foreach (var cooldown in states.Cooldowns)
        {
            uint remaining = (uint)Math.Min(uint.MaxValue, (cooldown.Ready - now + 999) / 1000);
            deliveries.Add(new(player, new SkillCooldown(true, checked((ushort)cooldown.Group), remaining, remaining)));
        }
    }

    private void PollNaturalRecovery(OnlinePlayer peer, IReadOnlyCollection<OnlinePlayer> peers,
        double now, double sight, List<WorldDelivery> deliveries)
    {
        int second = checked((int)(now + peer.AutoId * (WorldClock.StepMs / 1000.0)));
        int previous = peer.RecoverySecond ?? second;
        if (second <= previous || peer.CombatHealth <= 0 || peer.DeadAreaId != 0)
        {
            peer.RecoverySecond = second;
            return;
        }
        if (ReadPlayerState(peer) is not { } snapshot) return;
        var save = controlPlane.Materialize(snapshot);
        var attributes = PlayerAttributes.Read(save);
        if (!attributes.ContainsKey(4) || !attributes.ContainsKey(5) || !attributes.ContainsKey(6) || !attributes.ContainsKey(PlayerAttributeIds.Career))
        {
            peer.RecoverySecond = second;
            return;
        }
        var recovered = NaturalRecovery.Apply(WithCombatVitals(peer, save), (ushort)peer.AutoId, previous, second, onlineSkills!.Recovery, peer.InFight);
        if (recovered.Changes.Count > 0)
        {
            peer.CombatHealth = recovered.Changes.GetValueOrDefault(PlayerAttributeIds.Health, peer.CombatHealth);
            peer.CombatMana = recovered.Changes.GetValueOrDefault(PlayerAttributeIds.Mana, peer.CombatMana);
            peer.CombatStamina = recovered.Changes.GetValueOrDefault(PlayerAttributeIds.CurrentStamina, peer.CombatStamina);
            peer.MarkVitalsDirty();
            foreach (var (message, ownerOnly) in recovered.Notices)
            {
                if (ownerOnly) deliveries.Add(new(peer, message));
                else foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, message));
            }
        }
        peer.RecoverySecond = second;
    }

    private void PollRage(OnlinePlayer peer, IReadOnlyCollection<OnlinePlayer> peers,
        double now, double sight, List<WorldDelivery> deliveries)
    {
        if (!peer.UsesNativeWorldFeatures || peer.CombatHealth <= 0 || peer.Appearance.Career is not (1 or 2)) return;
        bool fighting = peer.InFight;
        peer.RageClock.Poll(now, (ushort)peer.AutoId, peer.Appearance.Career, fighting, double.NegativeInfinity,
            amount => ChangeSkillRage(peer, amount, Viewers(peer, peers, sight), deliveries));
    }

    private CharacterSnapshot? ReadPlayerState(OnlinePlayer player) =>
        controlPlane.ReadCharacter(player.AccountId, player.CharacterId);

    private byte[]? ReadPlayerSave(OnlinePlayer player) =>
        ReadPlayerState(player) is { } state ? controlPlane.Materialize(state) : null;

    private void WritePlayerSave(CharacterSnapshot previous, byte[] updated) =>
        controlPlane.UpdateCharacter(previous, updated);
}
