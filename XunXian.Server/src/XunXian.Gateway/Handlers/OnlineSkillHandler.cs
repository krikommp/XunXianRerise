using System.Buffers.Binary;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Persistence;

namespace XunXian.Gateway.Handlers;

public sealed partial class CombatPacketHandler
{
    private static readonly bool TraceSkills = Environment.GetEnvironmentVariable("XUNXIAN_TRACE_WORLD") == "1";
    internal sealed record Target(GatewayPeerSession? Player, OnlineNpc? Npc)
    {
        private readonly int? playerId = Player?.AutoId;
        private readonly int? npcObjectId = Npc?.ObjectId;
        public Vec3F Position => Player?.Position ?? Npc!.Position;
        public bool Present(GatewayPeerSession source) => Player is { InWorld: true, CombatHealth: > 0 }
            ? Player.AutoId == playerId && Player.SharesScene(source)
            : Npc is { Actor.IsAlive: true } && Npc.ObjectId == npcObjectId && Npc.SceneId == source.SceneId && Npc.Line == source.GzsIndex;
    }

    internal sealed record OnlineCast(TimedSkillCast Clock, int Scene, ushort Skill, double Sight, Target? Target, uint Seed);
    internal sealed record SkillApproach(WorldSkillTaskCommand Request, Target Target, GroundMotion Motion,
        RefreshPlacement Destination, double Sight);
    internal sealed record ProjectileImpact(Target Target, CastContact Hit, ushort Skill, ushort Yaw, int Scene, double Due, double Sight);

    internal sealed record PeriodicRage(ushort Group, double Next, double End, int Interval, int Amount);
    private IOnlineSkillRules? onlineSkills;

    internal IOnlineSkillRules? Rules => onlineSkills;
    public void ConfigureSkills(IOnlineSkillRules rules) => onlineSkills = rules;

    private static void TraceNpcCreate(GatewayPeerSession peer, OnlineNpc npc, byte[] packet)
    {
        if (TraceSkills)
            Console.WriteLine($"{DateTimeOffset.Now:O} NPC visible peer={peer.PeerSlot} actor={npc.ObjectId} template={npc.TemplateId} level={npc.Level} wireLevel={packet[9]} nav=0x{npc.NavId:X16}");
    }

    public IReadOnlyList<OutboundDelivery> HandleTargetSelection(GatewayPeerSession peer, ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> peers, double sight)
    {
        if (!peer.InWorld) return [];
        ushort targetId = BinaryPrimitives.ReadUInt16LittleEndian(body[1..]);
        bool visible = targetId == 0 || peers.Any(player => player.AutoId == targetId && player != peer &&
            player.InWorld && player.SharesScene(peer) && Vec3F.DistanceXZ(peer.Position, player.Position) <= sight) ||
            FindVisibleNpc(peer, targetId, sight) != null;
        return visible ? [new(peer, 0, GatewayWorldEntry.EncodeUntarget((ushort)peer.AutoId, targetId))] : [];
    }

    private OnlineNpc? FindVisibleNpc(GatewayPeerSession peer, ushort targetId, double sight) =>
        npcs.FirstOrDefault(npc => npc.ObjectId == targetId && npc.SceneId == peer.SceneId && npc.Line == peer.GzsIndex && npc.Alive &&
            peer.VisibleNpcs.Contains(targetId) && Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight);

    private IReadOnlyList<OutboundDelivery> BeginOnlineCast(GatewayPeerSession peer, WorldSkillTaskCommand request,
        IReadOnlyCollection<GatewayPeerSession> peers, double sight)
    {
        if (!peer.InWorld || onlineSkills == null || ReadPlayerSave(peer) is not { } save)
            return [];
        if (peer.OnlineCast is { } running)
            return running.Skill == request.SkillId ? [] : RejectSkill(peer, request.SkillId, "another cast is active", 0x29);
        if (peer.CombatHealth <= 0 || peer.DeadAreaId != 0)
            return RejectSkill(peer, request.SkillId, "caster is dead");
        int rank = SavedSkills.ReadPlayerSkills(save).GetValueOrDefault(request.SkillId);
        if (rank <= 0) return RejectSkill(peer, request.SkillId, "skill not learned");

        var targetPeer = peers.FirstOrDefault(p => p.AutoId == request.TargetId && p != peer && p.InWorld &&
            p.SharesScene(peer) && p.CombatHealth > 0 && Vec3F.DistanceXZ(peer.Position, p.Position) <= sight);
        var npc = FindVisibleNpc(peer, request.TargetId, sight);
        if (npc is { Attackable: false }) return RejectSkill(peer, request.SkillId, "non-combat target");
        Target? target = targetPeer != null || npc != null ? new(targetPeer, npc) : null;
        if (peer.SkillApproach?.Request is { } walking && walking.SkillId == request.SkillId && walking.TargetId == request.TargetId)
            return [];
        peer.SkillApproach = null;
        CastProgram program;
        try
        {
            program = onlineSkills.Compile(request.SkillId, rank,
                peer.ActiveStates.Values.Select(state => (int)state.Group).ToHashSet(), targetDown: false, NextDraw);
            if (!onlineSkills.HasWeapons(save, program.WeaponFlags))
                return RejectSkill(peer, request.SkillId, "required equipment missing");
            if (program.RequiresTarget)
            {
                if (target == null) return RejectSkill(peer, request.SkillId, "target unavailable", 0x94);
                _ = DamageFor(peer, target, program.Effects.OfType<CastContact>().First(), save);
            }
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return RejectSkill(peer, request.SkillId, error.Message);
        }

        long now = Environment.TickCount64;
        var key = (peer.CharacterId, program.CooldownGroup);
        if (program.Cooldown > 0 && cooldownUntilMs.TryGetValue(key, out long ready) && now < ready)
            return peer.OriginalClient ? RejectSkill(peer, request.SkillId, "cooldown active")
                : [new(peer, 0, GatewayWorldEntry.EncodeFightStatus((ushort)peer.AutoId, false))];
        foreach (var cost in program.Effects.OfType<CastSpend>().GroupBy(cost => cost.Attribute))
            if (PlayerAttributes.Read(save).GetValueOrDefault(cost.Key) < cost.Sum(x => x.Amount))
                return RejectSkill(peer, request.SkillId, "insufficient resources");

        double start = now / 1000.0;
        if (program.RequiresTarget && target != null)
        {
            float reach = program.Reach + TargetRadii(peer, target);
            if (Vec3F.DistanceXZ(peer.Position, target.Position) > reach)
                return program.AutoApproach && TryBeginApproach(peer, request, target, reach, start, sight, peers) is { } move
                    ? move : RejectSkill(peer, request.SkillId, "target out of cast range", 0x8A);
        }
        ushort actor = (ushort)peer.AutoId;
        uint seed = (uint)Random.Shared.Next();
        ushort outgoingTarget = 0;
        var aim = peer.Position;
        ulong aimNavigation = peer.AreaId;
        var viewers = Viewers(peer, peers, sight).ToArray();
        var deliveries = new List<OutboundDelivery>();
        if (program.RequiresTarget && target != null)
        {
            outgoingTarget = request.TargetId;
            aim = target.Position;
            aimNavigation = target.Npc?.NavId ?? target.Player!.AreaId;
            if (peer.Position.X != aim.X || peer.Position.Z != aim.Z)
            {
                peer.Yaw = (ushort)SkillMotionMath.WorldHeading(peer.Position, aim);
                var facing = GatewayWorldEntry.EncodeFacing(actor, peer.Yaw);
                foreach (var viewer in viewers) deliveries.Add(new(viewer, 0, facing));
            }
        }
        else if (request.TargetId == actor)
        {
            outgoingTarget = actor;
        }
        peer.StopWalk();
        peer.OnlineCast = new(new TimedSkillCast(program, start), peer.SceneId, request.SkillId, sight,
            program.RequiresTarget ? target : null, seed);
        var packet = GatewayWorldEntry.EncodeSkillStart(actor, request.SkillId, outgoingTarget, 0, seed,
            peer.Yaw, aim.X, aim.Z, aimNavigation);
        foreach (var viewer in viewers) deliveries.Add(new(viewer, 0, packet));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} CAST start peer={peer.PeerSlot} skill={request.SkillId} target={outgoingTarget} yaw={peer.Yaw}");
        if (program.Cooldown > 0)
        {
            cooldownUntilMs[key] = now + 1000L * program.Cooldown;
            deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodeCooldown(true, program.CooldownGroup, (uint)program.Cooldown, (uint)program.Cooldown)));
        }
        return deliveries;
    }

    private float TargetRadii(GatewayPeerSession peer, Target target) => onlineSkills!.ActorRadius(peer.Appearance.Model) +
        onlineSkills.ActorRadius(target.Npc?.TemplateId ?? target.Player!.Appearance.Model);

    private static IReadOnlyList<OutboundDelivery> RejectSkill(GatewayPeerSession peer, ushort skill, string reason, ushort code = 0x93)
    {
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} CAST rejected peer={peer.PeerSlot} skill={skill} reason={reason}");
        var packet = new byte[61];
        packet[0] = 0x71;
        packet[1] = 0xBA;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(3), code);
        if (peer.OnlineCast != null) return [new(peer, 0, packet)];
        return [new(peer, 0, packet), new(peer, 0, GatewayWorldEntry.EncodeSkillStop((ushort)peer.AutoId, peer.Yaw))];
    }

    private static IEnumerable<GatewayPeerSession> Viewers(GatewayPeerSession peer,
        IReadOnlyCollection<GatewayPeerSession> peers, double sight) => peers.Where(viewer => viewer.InWorld &&
            viewer.SharesScene(peer) && Vec3F.DistanceXZ(viewer.Position, peer.Position) <= sight);

    private void AdvanceOnlineSkills(GatewayPeerSession peer, IReadOnlyCollection<GatewayPeerSession> peers,
        double now, List<OutboundDelivery> deliveries)
    {
        if (peer.CombatHealth <= 0)
        {
            peer.OnlineCast = null;
            peer.SkillApproach = null;
            peer.SkillProjectiles.Clear();
            peer.SkillRageStates.Clear();
            return;
        }
        AdvanceSkillApproach(peer, peers, now, deliveries);
        foreach (var impact in peer.SkillProjectiles.Where(impact => impact.Due <= now).ToArray())
        {
            peer.SkillProjectiles.Remove(impact);
            if (peer.SceneId != impact.Scene || !impact.Target.Present(peer) || ReadPlayerSave(peer) is not { } save) continue;
            if (Vec3F.DistanceXZ(peer.Position, impact.Target.Position) > impact.Hit.Reach + TargetRadii(peer, impact.Target) ||
                !SkillMotionMath.InArc(peer.Position, impact.Target.Position, impact.Yaw, impact.Hit.Arc))
                continue;
            var viewers = Viewers(peer, peers, impact.Sight).ToArray();
            try
            {
                ApplyOnlineHit(peer, impact.Target, DamageFor(peer, impact.Target, impact.Hit, save), peers, now, deliveries);
                if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} CAST projectile impact peer={peer.PeerSlot} skill={impact.Skill}");
            }
            catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
            {
                deliveries.AddRange(RejectSkill(peer, impact.Skill, error.Message));
            }
        }
        if (peer.OnlineCast is { } cast)
        {
            var target = cast.Target;
            var viewers = Viewers(peer, peers, cast.Sight).ToArray();
            bool ended = peer.SceneId != cast.Scene || (target != null && !target.Present(peer)) || cast.Clock.Advance(now, effect =>
                ApplyCastEffect(peer, target, cast, effect, viewers, peers, now, deliveries));
            if (ended)
            {
                peer.OnlineCast = null;
                if (OnlineSkillRules.IsMeleeBasic(cast.Skill) && target?.Present(peer) == true && target.Npc?.Actor.IsAlive == true)
                {
                    var next = new WorldSkillTaskCommand(cast.Skill, (ushort)target.Npc.ObjectId,
                        (peer.Position.X, peer.Position.Y, peer.Position.Z), peer.AreaId,
                        (target.Position.X, target.Position.Y, target.Position.Z), target.Npc.NavId, 0);
                    deliveries.AddRange(BeginOnlineCast(peer, next, peers, cast.Sight));
                }
            }
        }
        foreach (var (serial, pulse) in peer.SkillRageStates.ToArray())
        {
            if (!peer.ActiveStates.TryGetValue(serial, out var active) || active.Group != pulse.Group)
            {
                peer.SkillRageStates.Remove(serial);
                continue;
            }
            double next = pulse.Next;
            while (next <= Math.Min(pulse.End, now))
            {
                if (!ChangeSkillRage(peer, pulse.Amount, Viewers(peer, peers, 60), deliveries)) break;
                next += pulse.Interval;
            }
            if (next > pulse.End) peer.SkillRageStates.Remove(serial);
            else peer.SkillRageStates[serial] = pulse with { Next = next };
        }
    }

    private bool ApplyCastEffect(GatewayPeerSession peer, Target? target, OnlineCast cast, CastEffect effect,
        IReadOnlyList<GatewayPeerSession> viewers, IReadOnlyCollection<GatewayPeerSession> peers, double now, List<OutboundDelivery> deliveries)
    {
        var save = ReadPlayerSave(peer);
        if (save == null) return false;
        try
        {
            switch (effect)
            {
                case CastSpend cost:
                    int value = PlayerAttributes.Read(save).GetValueOrDefault(cost.Attribute) - cost.Amount;
                    if (value < 0) return false;
                    WritePlayerSave(peer, SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [cost.Attribute] = value }));
                    if (cost.Attribute == PlayerAttributeIds.Mana) peer.CombatMana = value;
                    deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodePlayerAttribute((ushort)cost.Attribute, value)));
                    break;
                case CastRage rage:
                    if (!ChangeSkillRage(peer, rage.Amount, viewers, deliveries)) return false;
                    break;
                case CastState state:
                    if (!AddSkillState(peer, state, now, viewers, deliveries)) return false;
                    break;
                case CastContact hit when target != null:
                    if (!target.Present(peer)) break;
                    float distance = Vec3F.DistanceXZ(peer.Position, target.Position);
                    if (hit.TravelPerStep > 0)
                    {
                        double travel = Math.Max(1, Math.Truncate(distance / hit.TravelPerStep)) * (WorldClock.StepMs / 1000d);
                        peer.SkillProjectiles.Add(new(target, hit, cast.Skill, peer.Yaw, cast.Scene, now + travel, cast.Sight));
                    }
                    else if (distance <= hit.Reach + TargetRadii(peer, target) &&
                             SkillMotionMath.InArc(peer.Position, target.Position, peer.Yaw, hit.Arc))
                        ApplyOnlineHit(peer, target, DamageFor(peer, target, hit, save), peers, now, deliveries);
                    break;
            }
            if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} CAST effect peer={peer.PeerSlot} skill={cast.Skill} type={effect.GetType().Name}");
            return true;
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            deliveries.AddRange(RejectSkill(peer, cast.Skill, error.Message));
            return false;
        }
    }

    private bool AddSkillState(GatewayPeerSession peer, CastState state, double now,
        IReadOnlyList<GatewayPeerSession> viewers, List<OutboundDelivery> deliveries)
    {
        ushort serial = Enumerable.Range(1, 100).Select(i => (ushort)i).FirstOrDefault(i => !peer.ActiveStates.ContainsKey(i));
        if (serial == 0) return false;
        double end = now + state.Duration;
        peer.ActiveStates[serial] = (state.Group, end);
        if (state.Interval > 0 && state.Rage != 0)
            peer.SkillRageStates[serial] = new(state.Group, now + state.Interval, end, state.Interval, state.Rage);
        byte[] packet = GatewayWorldEntry.EncodeSwordState((ushort)peer.AutoId, state.Group, serial, remove: false, duration: state.Duration);
        foreach (var viewer in viewers) deliveries.Add(new(viewer, 0, packet));
        return true;
    }

    private bool ChangeSkillRage(GatewayPeerSession peer, int amount, IEnumerable<GatewayPeerSession> viewers,
        List<OutboundDelivery> deliveries)
    {
        if (ReadPlayerSave(peer) is not { } save || RageChange.Apply(save, (ushort)peer.AutoId, amount, 2) is not { } change)
            return false;
        if (change.Attribute != null)
        {
            WritePlayerSave(peer, change.Save);
            deliveries.Add(new(peer, 0, change.Attribute));
        }
        if (change.Broadcast is { } ratio)
            foreach (var viewer in viewers) deliveries.Add(new(viewer, 0, ratio));
        return true;
    }

    private int DamageFor(GatewayPeerSession peer, Target target, CastContact hit, byte[] save) =>
        onlineSkills!.PhysicalDamage(save, hit, target.Npc?.TemplateId,
            target.Player is { } player ? ReadPlayerSave(player) : null,
            peer.ActiveStates.Values.Where(state => state.ExpiresAt > Environment.TickCount64 / 1000d).Select(state => state.Group));

    private void ApplyOnlineHit(GatewayPeerSession peer, Target target, int damage, IReadOnlyCollection<GatewayPeerSession> viewers,
        double now, List<OutboundDelivery> deliveries)
    {
        peer.LastCombatMs = Environment.TickCount64;
        if (target.Player is { } player)
        {
            int lost = Math.Min(player.CombatHealth, damage);
            player.CombatHealth -= lost;
            player.LastCombatMs = peer.LastCombatMs;
            PersistPlayerAttributes(player, new Dictionary<int, int> { [PlayerAttributeIds.Health] = player.CombatHealth });
            deliveries.Add(new(player, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            deliveries.Add(new(player, 0, GatewayWorldEntry.EncodeFightStatus((ushort)player.AutoId, true)));
            deliveries.Add(new(peer, 0, peer.OriginalClient
                ? GatewayWorldEntry.EncodeCombatValue((ushort)player.AutoId, (uint)lost, 5)
                : GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            if (player.CombatHealth == 0)
                foreach (var observer in viewers.Where(v => v.SharesScene(player) && (v == player || v == peer)))
                    deliveries.Add(new(observer, 0, GatewayWorldEntry.EncodeCharacterDeath((ushort)player.AutoId)));
            return;
        }
        var npc = target.Npc!;
        if (!npc.Actor.IsAlive) return;
        int applied = Math.Min(npc.Actor.Health, damage);
        if (fieldEngine != null) fieldEngine.OnDamaged(npc.Actor, peer.AutoId, applied, applied, percentageThreat: false);
        else npc.Actor.Health -= applied;
        if (TraceSkills)
            Console.WriteLine($"{DateTimeOffset.Now:O} CAST hit peer={peer.PeerSlot} target={npc.ObjectId} damage={applied} health={npc.Actor.Health}");
        ushort ratio = (ushort)Math.Ceiling(npc.Actor.Health * 100.0 / Math.Max(1, npc.Actor.MaxHealth));
        var health = GatewayWorldEntry.EncodeHealthRatio((ushort)npc.ObjectId, ratio);
        var hit = GatewayWorldEntry.EncodeCombatValue((ushort)npc.ObjectId, (uint)applied, 5);
        foreach (var viewer in viewers.Where(v => v.VisibleNpcs.Contains(npc.ObjectId)))
        {
            deliveries.Add(new(viewer, 0, health));
            deliveries.Add(new(viewer, 0, hit));
        }
        if (!npc.Actor.IsAlive) HandleNpcDeath(npc, now, viewers.Where(v => v.VisibleNpcs.Contains(npc.ObjectId)).ToList(), deliveries);
    }
}
