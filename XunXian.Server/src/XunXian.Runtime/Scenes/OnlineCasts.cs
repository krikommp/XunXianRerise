using XunXian.Core;
using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Scripting.Modules;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineCombat
{
    internal sealed record Target(OnlinePlayer? Player, OnlineNpc? Npc)
    {
        private readonly int? playerId = Player?.AutoId;
        private readonly int? npcObjectId = Npc?.ObjectId;
        public Vec3F Position => Player?.Position ?? Npc!.Position;
        public bool Present(OnlinePlayer source) => Player is { InWorld: true, CombatHealth: > 0 }
            ? Player.AutoId == playerId && Player.SharesScene(source)
            : Npc is { Actor.IsAlive: true } && Npc.ObjectId == npcObjectId && Npc.SceneId == source.SceneId && Npc.Line == source.GzsIndex;
    }

    internal sealed record OnlineCast(TimedSkillCast Clock, int Scene, ushort Skill, double Sight, Target? Target, uint Seed,
        SkillSelection Selection);
    internal sealed record SkillApproach(CastIntent Request, Target Target, GroundMotion Motion,
        RefreshPlacement Destination, double Sight, SkillSelection Selection);
    internal sealed record ProjectileImpact(Target Target, CastContact Hit, ushort Skill, ushort Yaw, int Scene, double Due,
        double Sight, SkillSelection Selection);

    internal sealed class SkillSelection(IOnlineSkillRules rules, ModuleLease? lease) : IDisposable
    {
        private int count = 1;
        public IOnlineSkillRules Rules { get; } = rules;
        public SkillSelection Retain()
        {
            count++;
            return this;
        }
        public void Dispose()
        {
            if (--count == 0) lease?.Dispose();
        }
    }

    internal sealed record PeriodicRage(ushort Group, double Next, double End, int Interval, int Amount);
    private IOnlineSkillRules? onlineSkills;
    public string? SkillModule { get; set; }
    internal WorldModules? ModuleCatalog { get; set; }

    internal IOnlineSkillRules? Rules => onlineSkills;
    public void ConfigureSkills(IOnlineSkillRules rules) => onlineSkills = rules;

    private SkillSelection? SelectSkills()
    {
        if (SkillModule != null && ModuleCatalog?.Acquire(SkillModule) is { } lease)
        {
            if (lease.Manifest.Domain == ModuleDomain.Skill && lease.Module is IOnlineSkillRules rules) return new(rules, lease);
            lease.Dispose();
        }
        return onlineSkills == null ? null : new(onlineSkills, null);
    }

    public IReadOnlyList<WorldDelivery> HandleTargetSelection(OnlinePlayer peer, ushort targetId,
        IReadOnlyCollection<OnlinePlayer> peers, double sight)
    {
        if (!peer.InWorld) return [];
        bool visible = targetId == 0 || peers.Any(player => player.AutoId == targetId && player != peer &&
            player.InWorld && player.SharesScene(peer) && Vec3F.DistanceXZ(peer.Position, player.Position) <= sight) ||
            FindVisibleNpc(peer, targetId, sight) != null;
        return visible ? [new(peer, new TargetSelection((ushort)peer.AutoId, targetId))] : [];
    }

    private OnlineNpc? FindVisibleNpc(OnlinePlayer peer, ushort targetId, double sight) =>
        World.FindNpc(peer.SceneId, peer.GzsIndex, targetId) is { Alive: true } npc &&
            peer.VisibleNpcs.Contains(targetId) && Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight ? npc : null;

    private IReadOnlyList<WorldDelivery> BeginOnlineCast(OnlinePlayer peer, CastIntent request,
        IReadOnlyCollection<OnlinePlayer> peers, double sight, double? at = null, SkillSelection? pinned = null)
    {
        using var selected = pinned?.Retain() ?? SelectSkills();
        if (!peer.InWorld || selected == null || ReadPlayerSave(peer) is not { } save)
            return [];
        var rules = selected.Rules;
        if (peer.OnlineCast is { } running)
            return running.Skill == request.SkillId ? [] : RejectSkill(peer, request.SkillId, "another cast is active", SkillRejection.Busy);
        if (peer.CombatHealth <= 0 || peer.DeadAreaId != 0)
            return RejectSkill(peer, request.SkillId, "caster is dead");
        int rank = SavedSkills.ReadPlayerSkills(save).GetValueOrDefault(request.SkillId);
        if (rank <= 0) return RejectSkill(peer, request.SkillId, "skill not learned");

        var targetPeer = peers.FirstOrDefault(p => p.AutoId == request.TargetId && p != peer && p.InWorld &&
            p.SharesScene(peer) && p.CombatHealth > 0 && Vec3F.DistanceXZ(peer.Position, p.Position) <= sight);
        if (targetPeer != null && Hostile?.Invoke(peer, targetPeer) == false)
            return RejectSkill(peer, request.SkillId, "friendly target");
        var npc = FindVisibleNpc(peer, request.TargetId, sight);
        if (npc?.Summoner == peer) return RejectSkill(peer, request.SkillId, "friendly summon");
        if (npc is { Attackable: false }) return RejectSkill(peer, request.SkillId, "non-combat target");
        Target? target = targetPeer != null || npc != null ? new(targetPeer, npc) : null;
        if (peer.SkillApproach?.Request is { } walking && walking.SkillId == request.SkillId && walking.TargetId == request.TargetId)
            return [];
        peer.SkillApproach = null;
        CastProgram program;
        try
        {
            program = rules.Compile(request.SkillId, rank,
                peer.ActiveStates.Values.Select(state => (int)state.Group).ToHashSet(), targetDown: false, NextDraw);
            if (summons.ContainsKey(request.SkillId))
                program = program with { Effects = program.Effects.Append(new CastSummon(program.Duration)).OrderBy(effect => effect.At).ToArray() };
            if (!rules.HasWeapons(save, program.WeaponFlags))
                return RejectSkill(peer, request.SkillId, "required equipment missing");
            if (program.RequiresTarget)
            {
                if (target == null) return RejectSkill(peer, request.SkillId, "target unavailable", SkillRejection.TargetUnavailable);
                _ = DamageFor(rules, peer, target, program.Effects.OfType<CastContact>().First(), save, at ?? clock());
            }
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return RejectSkill(peer, request.SkillId, error.Message);
        }

        double start = at ?? clock();
        long now = (long)(start * 1000);
        var key = (peer.CharacterId, program.CooldownGroup);
        if (program.Cooldown > 0 && cooldownUntilMs.TryGetValue(key, out long ready) && now < ready)
            return peer.UsesNativeWorldFeatures ? RejectSkill(peer, request.SkillId, "cooldown active")
                : [new(peer, new FightStatus((ushort)peer.AutoId, false))];
        foreach (var cost in program.Effects.OfType<CastSpend>().GroupBy(cost => cost.Attribute))
            if (PlayerAttributes.Read(save).GetValueOrDefault(cost.Key) < cost.Sum(x => x.Amount))
                return RejectSkill(peer, request.SkillId, "insufficient resources");

        if (program.RequiresTarget && target != null)
        {
            float reach = program.Reach + TargetRadii(rules, peer, target);
            if (Vec3F.DistanceXZ(peer.Position, target.Position) > reach)
                return program.AutoApproach && TryBeginApproach(peer, request, target, reach, start, sight, peers, selected) is { } move
                    ? move : RejectSkill(peer, request.SkillId, "target out of cast range", SkillRejection.OutOfRange);
        }
        ushort actor = (ushort)peer.AutoId;
        uint seed = (uint)NextDraw(int.MaxValue);
        ushort outgoingTarget = 0;
        var aim = peer.Position;
        ulong aimNavigation = peer.AreaId;
        var viewers = Viewers(peer, peers, sight).ToArray();
        var deliveries = new List<WorldDelivery>();
        if (program.RequiresTarget && target != null)
        {
            outgoingTarget = request.TargetId;
            aim = target.Position;
            aimNavigation = target.Npc?.NavId ?? target.Player!.AreaId;
            if (peer.Position.X != aim.X || peer.Position.Z != aim.Z)
            {
                peer.Yaw = (ushort)SkillMotionMath.WorldHeading(peer.Position, aim);
                var facing = new Facing(actor, peer.Yaw);
                foreach (var viewer in viewers) deliveries.Add(new(viewer, facing));
            }
        }
        else if (request.TargetId == actor)
        {
            outgoingTarget = actor;
        }
        peer.StopWalk();
        peer.OnlineCast = new(new TimedSkillCast(program, start), peer.SceneId, request.SkillId, sight,
            program.RequiresTarget ? target : null, seed, selected.Retain());
        var packet = new SkillStart(actor, request.SkillId, outgoingTarget, 0, seed,
            peer.Yaw, aim.X, aim.Z, aimNavigation);
        foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
        if (program.Cooldown > 0)
        {
            cooldownUntilMs[key] = now + 1000L * program.Cooldown;
            deliveries.Add(new(peer, new SkillCooldown(true, program.CooldownGroup, (uint)program.Cooldown, (uint)program.Cooldown)));
        }
        return deliveries;
    }

    private static float TargetRadii(IOnlineSkillRules rules, OnlinePlayer peer, Target target) => rules.ActorRadius(peer.Appearance.Model) +
        rules.ActorRadius(target.Npc?.TemplateId ?? target.Player!.Appearance.Model);

    private static IReadOnlyList<WorldDelivery> RejectSkill(OnlinePlayer peer, ushort skill, string reason, SkillRejection code = SkillRejection.Denied)
    {
        var packet = new SkillRejected(code);
        if (peer.OnlineCast != null) return [new(peer, packet)];
        return [new(peer, packet), new(peer, new SkillStop((ushort)peer.AutoId, peer.Yaw))];
    }

    private static IEnumerable<OnlinePlayer> Viewers(OnlinePlayer peer,
        IReadOnlyCollection<OnlinePlayer> peers, double sight) => peers.Where(viewer => viewer.InWorld &&
            viewer.SharesScene(peer) && Vec3F.DistanceXZ(viewer.Position, peer.Position) <= sight);

    private void AdvanceOnlineSkills(OnlinePlayer peer, IReadOnlyCollection<OnlinePlayer> peers, double sightRadius,
        double now, List<WorldDelivery> deliveries)
    {
        if (peer.CombatHealth <= 0)
        {
            peer.OnlineCast = null;
            peer.SkillApproach = null;
            peer.ClearSkillProjectiles();
            peer.SkillRageStates.Clear();
            return;
        }
        AdvanceSkillApproach(peer, peers, now, deliveries);
        foreach (var impact in peer.SkillProjectiles.Where(impact => impact.Due <= now).ToArray())
        {
            peer.SkillProjectiles.Remove(impact);
            using var selection = impact.Selection;
            if (peer.SceneId != impact.Scene || !impact.Target.Present(peer) || ReadPlayerSave(peer) is not { } save) continue;
            if (Vec3F.DistanceXZ(peer.Position, impact.Target.Position) > impact.Hit.Reach + TargetRadii(selection.Rules, peer, impact.Target) ||
                !SkillMotionMath.InArc(peer.Position, impact.Target.Position, impact.Yaw, impact.Hit.Arc))
                continue;
            try
            {
                ApplyOnlineHit(peer, impact.Target, DamageFor(selection.Rules, peer, impact.Target, impact.Hit, save, now),
                    peers, impact.Sight, now, deliveries);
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
                    var next = new CastIntent(cast.Skill, (ushort)target.Npc.ObjectId);
                    deliveries.AddRange(BeginOnlineCast(peer, next, peers, cast.Sight, now));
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
                if (!ChangeSkillRage(peer, pulse.Amount, Viewers(peer, peers, sightRadius), deliveries)) break;
                next += pulse.Interval;
            }
            if (next > pulse.End) peer.SkillRageStates.Remove(serial);
            else peer.SkillRageStates[serial] = pulse with { Next = next };
        }
    }

    private bool ApplyCastEffect(OnlinePlayer peer, Target? target, OnlineCast cast, CastEffect effect,
        IReadOnlyList<OnlinePlayer> viewers, IReadOnlyCollection<OnlinePlayer> peers, double now, List<WorldDelivery> deliveries)
    {
        var snapshot = ReadPlayerState(peer);
        if (snapshot == null) return false;
        var save = controlPlane.Materialize(snapshot);
        try
        {
            switch (effect)
            {
                case CastSpend cost:
                    int value = PlayerAttributes.Read(save).GetValueOrDefault(cost.Attribute) - cost.Amount;
                    if (value < 0) return false;
                    WritePlayerSave(snapshot, SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [cost.Attribute] = value }));
                    if (cost.Attribute == PlayerAttributeIds.Mana) peer.CombatMana = value;
                    deliveries.Add(new(peer, new PlayerAttribute((ushort)cost.Attribute, value)));
                    break;
                case CastRage rage:
                    if (!ChangeSkillRage(peer, rage.Amount, viewers, deliveries)) return false;
                    break;
                case CastState state:
                    if (!AddSkillState(peer, state, now, viewers, deliveries)) return false;
                    break;
                case CastSummon:
                    SpawnSummon(peer, cast.Skill, now, save);
                    break;
                case CastContact hit when target != null:
                    if (!target.Present(peer)) break;
                    float distance = Vec3F.DistanceXZ(peer.Position, target.Position);
                    if (hit.TravelPerStep > 0)
                    {
                        double travel = Math.Max(1, Math.Truncate(distance / hit.TravelPerStep)) * (WorldClock.StepMs / 1000d);
                        peer.SkillProjectiles.Add(new(target, hit, cast.Skill, peer.Yaw, cast.Scene, now + travel, cast.Sight,
                            cast.Selection.Retain()));
                    }
                    else if (distance <= hit.Reach + TargetRadii(cast.Selection.Rules, peer, target) &&
                             SkillMotionMath.InArc(peer.Position, target.Position, peer.Yaw, hit.Arc))
                        ApplyOnlineHit(peer, target, DamageFor(cast.Selection.Rules, peer, target, hit, save, now),
                            peers, cast.Sight, now, deliveries);
                    break;
            }
            return true;
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            deliveries.AddRange(RejectSkill(peer, cast.Skill, error.Message));
            return false;
        }
    }

    private bool AddSkillState(OnlinePlayer peer, CastState state, double now,
        IReadOnlyList<OnlinePlayer> viewers, List<WorldDelivery> deliveries)
    {
        ushort serial = Enumerable.Range(1, 100).Select(i => (ushort)i).FirstOrDefault(i => !peer.ActiveStates.ContainsKey(i));
        if (serial == 0) return false;
        double end = now + state.Duration;
        peer.ActiveStates[serial] = (state.Group, end);
        if (state.Interval > 0 && state.Rage != 0)
            peer.SkillRageStates[serial] = new(state.Group, now + state.Interval, end, state.Interval, state.Rage);
        var packet = new SwordState((ushort)peer.AutoId, state.Group, serial, Remove: false, Duration: state.Duration);
        foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
        return true;
    }

    private bool ChangeSkillRage(OnlinePlayer peer, int amount, IEnumerable<OnlinePlayer> viewers,
        List<WorldDelivery> deliveries)
    {
        if (ReadPlayerState(peer) is not { } snapshot) return false;
        var save = controlPlane.Materialize(snapshot);
        if (RageChange.Apply(save, (ushort)peer.AutoId, amount, 2) is not { } change) return false;
        if (change.Attribute != null)
        {
            WritePlayerSave(snapshot, change.Save);
            deliveries.Add(new(peer, change.Attribute));
        }
        if (change.Broadcast is { } ratio)
            foreach (var viewer in viewers) deliveries.Add(new(viewer, ratio));
        return true;
    }

    private int DamageFor(IOnlineSkillRules rules, OnlinePlayer peer, Target target, CastContact hit, byte[] save, double time) =>
        rules.PhysicalDamage(save, hit, target.Npc?.TemplateId,
            target.Player is { } player ? ReadPlayerSave(player) : null,
            peer.ActiveStates.Values.Where(state => state.ExpiresAt > time).Select(state => state.Group));

    private void ApplyOnlineHit(OnlinePlayer peer, Target target, int damage, IReadOnlyCollection<OnlinePlayer> viewers, double sight,
        double now, List<WorldDelivery> deliveries, bool fromSummon = false)
    {
        peer.LastCombatMs = (long)(now * 1000);
        if (target.Player is { } player)
        {
            if (ReadPlayerState(player) is not {} snapshot) return;
            var save = controlPlane.Materialize(snapshot);
            int lost = player.TakeDamage(damage, 0, save, blob => WritePlayerSave(snapshot, blob));
            if (lost == 0) return;
            player.LastCombatMs = peer.LastCombatMs;
            deliveries.Add(new(player, new PlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            deliveries.Add(new(player, new FightStatus((ushort)player.AutoId, true)));
            deliveries.Add(new(peer, peer.UsesNativeWorldFeatures
                ? new CombatValue((ushort)player.AutoId, (uint)lost, 5)
                : new PlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            if (player.CombatHealth == 0)
            {
                World.ClearSummons(player);
                foreach (var observer in viewers.Where(v => v == player || (v.InWorld && v.SharesScene(player) && Vec3F.DistanceXZ(v.Position, player.Position) <= sight)))
                    deliveries.Add(new(observer, new CharacterDeath((ushort)player.AutoId)));
            }
            return;
        }
        var npc = target.Npc!;
        if (!npc.Actor.IsAlive) return;
        int applied = Math.Min(npc.Actor.Health, damage);
        if (!fromSummon) AddSummonThreat(peer, npc);
        XunXian.Runtime.Combat.FieldCombatEngine.OnDamaged(npc.Actor, peer.AutoId, applied, applied, percentageThreat: false);
        ushort ratio = (ushort)Math.Ceiling(npc.Actor.Health * 100.0 / Math.Max(1, npc.Actor.MaxHealth));
        var health = new ActorRatio((ushort)npc.ObjectId, 8, ratio);
        var hit = new CombatValue((ushort)npc.ObjectId, (uint)applied, 5);
        foreach (var viewer in viewers.Where(v => v.VisibleNpcs.Contains(npc.ObjectId)))
        {
            deliveries.Add(new(viewer, health));
            deliveries.Add(new(viewer, hit));
        }
        if (npc.Actor.IsAlive) return;
        if (npc.Summoner != null) World.RemoveSummon(npc);
        else HandleNpcDeath(npc, now, viewers.Where(v => v.VisibleNpcs.Contains(npc.ObjectId)).ToList(), deliveries);
    }
}
