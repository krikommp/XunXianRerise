using XunXian.Core;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Protocol;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineCombat
{
    private sealed record NpcCast(TimedSkillCast Clock, OnlinePlayer Target, ushort Yaw, int ObjectId, double End, SkillSelection Selection)
    {
        public ActorRef TargetRef { get; } = new PlayerCombatActor(Target).Ref;
        public long SourceGeneration { get; init; }
    }
    private sealed record NpcProjectile(OnlinePlayer Target, CastContact Hit, ushort Yaw, int ObjectId, double Due, SkillSelection Selection)
    {
        public ActorRef TargetRef { get; } = new PlayerCombatActor(Target).Ref;
        public long SourceGeneration { get; init; }
    }
    private readonly Dictionary<OnlineNpc, NpcCast> npcCasts = [];
    private readonly List<(OnlineNpc Npc, NpcProjectile Projectile)> npcProjectiles = [];
    private sealed record CompiledNpcCast(ActorRef Source, OnlinePlayer Target, ushort Yaw, ActiveCastState State);
    private sealed record ScheduledUnit(ActiveMethodUnit Unit, ActiveCastState State, int Slot, int Scene, byte Line, ushort Yaw, double Sight);
    private readonly Dictionary<OnlineNpc, CompiledNpcCast> compiledNpcCasts = [];
    private readonly List<ScheduledUnit> compiledUnits = [];

    private void EndNpcCast(OnlineNpc npc)
    {
        if (npcCasts.Remove(npc, out var cast)) cast.Selection.Dispose();
        if (compiledNpcCasts.Remove(npc, out var compiled)) compiled.State.Dispose();
    }

    private void EndNpcProjectiles(OnlineNpc npc)
    {
        foreach (var launched in npcProjectiles.Where(item => item.Npc == npc).ToArray())
        {
            npcProjectiles.Remove(launched);
            launched.Projectile.Selection.Dispose();
        }
    }

    internal void ClearNpcAbilities()
    {
        foreach (var npc in npcCasts.Keys.ToArray()) EndNpcCast(npc);
        foreach (var npc in compiledNpcCasts.Keys.ToArray()) EndNpcCast(npc);
        foreach (var (npc, _) in npcProjectiles.ToArray()) EndNpcProjectiles(npc);
        foreach (var item in compiledUnits) item.Unit.Dispose();
        compiledUnits.Clear();
    }

    private void SweepNpcCasts()
    {
        foreach (var npc in npcCasts.Keys.Concat(compiledNpcCasts.Keys).ToArray())
            if (!npc.Actor.IsAlive || World.FindNpc(npc.SceneId, npc.Line, npc.ObjectId) != npc)
            {
                EndNpcCast(npc);
                EndNpcProjectiles(npc);
            }
    }

    private bool? BeginCompiledNpc(OnlineNpc npc, OnlinePlayer target, int skillId, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var (skill, behavior, lease, legacyOverride) = SelectCompiled(new(skillId, 1));
        if (legacyOverride || skill == null || (lease == null && (onlineSkills is not (null or OnlineSkillRules) ||
            onlineSkills != null && (NeedsLegacyUnitContact(skill) || skill.Methods.Any(method =>
                method.Costs.Any(cost => cost.Amount != 0))))))
        {
            lease?.Dispose();
            return null;
        }
        var source = new NpcCombatActor(npc);
        var victim = new PlayerCombatActor(target);
        var aim = new CastAim(target.Position, target.AreaId);
        ActiveCastState? state = new(skill, now, 0, victim.Ref, aim, behavior, lease);
        try
        {
            if (skill.Methods.FirstOrDefault(method => method.Slot == skill.EntrySlot) is not { } entry) return false;
            float radii = onlineSkills is { } rules ? rules.ActorRadius(npc.TemplateId) + rules.ActorRadius(target.Appearance.Model) : 0;
            if (!victim.IsAlive || Vec3F.DistanceXZ(npc.Position, target.Position) > entry.ReachMetres + radii ||
                SkillCastEngine.Validate(state, source, victim, WorldFrame(now)) != null) return false;
            ushort yaw = (ushort)SkillMotionMath.WorldHeading(npc.Position, target.Position);
            state.Seed = (uint)NextDraw(int.MaxValue);
            SkillCastEngine.Enter(state, source, victim, WorldFrame(now));
            npc.Actor.BusyUntil = now + entry.Frames * SkillCastEngine.Step;
            npc.Actor.NextActionAt = now + Math.Max(entry.Frames * SkillCastEngine.Step,
                npc.Actor.Profile.CooldownsSeconds.GetValueOrDefault(skillId, 1));
            var packet = CompiledStart(source.Ref, skill.Key, victim.Ref, aim, state.Seed, yaw, 0);
            compiledNpcCasts.Add(npc, new(source.Ref, target, yaw, state));
            state = null;
            foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
            return true;
        }
        catch (Exception error) when (IsSkillDataError(error)) { return false; }
        finally { state?.Dispose(); }
    }

    private bool AdvanceCompiledNpc(OnlineNpc npc, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        if (!compiledNpcCasts.TryGetValue(npc, out var cast)) return false;
        var source = new NpcCombatActor(npc);
        var target = new PlayerCombatActor(cast.Target);
        var state = cast.State;
        var result = CastAdvanceResult.Interrupted;
        try
        {
            if (cast.Source == source.Ref && peers.Contains(cast.Target) && target.SceneId == source.SceneId && target.Line == source.Line)
                result = SkillCastEngine.Advance(state, source, target, WorldFrame(now), now, NextDraw,
                    costs => costs.All(cost => cost.Amount == 0),
                    effect => ApplyCompiledNpcEffect(npc, cast, effect, now, sight, peers, deliveries),
                    slot =>
                    {
                        npc.Actor.BusyUntil = now + state.Method.Frames * SkillCastEngine.Step;
                        var packet = CompiledStart(source.Ref, state.Skill.Key, state.Target, state.Aim!.Value,
                            state.Seed, cast.Yaw, SkillCastEngine.WireMethod(slot));
                        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
                    });
        }
        catch (Exception error) when (IsSkillDataError(error)) { }
        if (result != CastAdvanceResult.Running) EndNpcCast(npc);
        if (result == CastAdvanceResult.Interrupted)
            foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, new SkillStop((ushort)npc.ObjectId, cast.Yaw)));
        return true;
    }

    private bool ApplyCompiledNpcEffect(OnlineNpc npc, CompiledNpcCast cast, CompiledSkillEvent effect,
        double now, double sight, IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var source = new NpcCombatActor(npc);
        switch (effect)
        {
            case CompiledState buff when buff.Mode is 0 or 3:
                return AddNpcState(npc, buff.Group, buff.DurationSeconds, now, sight, peers, deliveries);
            case CompiledContact contact when cast.Target.CombatHealth > 0:
                float radii = onlineSkills is { } rules ? rules.ActorRadius(cast.Target.Appearance.Model) : 0;
                if (!InContactRange(npc.Position, cast.Target.Position, cast.Yaw, contact, radii)) break;
                if (contact.Flight != null) ScheduleUnit(cast.State, source, contact, null, cast.Yaw, sight, now);
                else ApplyCompiledNpcHit(npc, cast.Target, cast.State, contact, cast.State.CurrentSlot, now, sight, peers, deliveries);
                break;
            case CompiledSpawnUnit spawn:
                ScheduleUnit(cast.State, source, null, spawn, cast.Yaw, sight, now);
                break;
        }
        return true;
    }

    private void ApplyCompiledNpcHit(OnlineNpc npc, OnlinePlayer target, ActiveCastState state, CompiledContact contact,
        int slot, double now, double sight, IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        int damage = CompiledDamage(null, npc, new(target, null), contact);
        var hit = SkillCastEngine.Hit(state, new NpcCombatActor(npc), new PlayerCombatActor(target), WorldFrame(now), new(damage, 0), slot);
        ApplyNpcDamage(npc, target, hit.Damage, now, sight, peers, deliveries);
    }

    private void ScheduleUnit(ActiveCastState state, CombatActor source, CompiledContact? contact,
        CompiledSpawnUnit? spawn, ushort yaw, double sight, double now)
    {
        var flight = contact?.Flight ?? spawn?.Flight;
        float distance = state.Aim is { } aim ? Vec3F.DistanceXZ(source.Position, aim.Position) : 0;
        double frames = flight is { Speed: > 0 } ? Math.Max(1, Math.Truncate(distance / flight.Speed)) : 1;
        if (flight is { Lifetime: > 0 }) frames = Math.Min(frames, flight.Lifetime);
        var unit = new ActiveMethodUnit(source.Ref, state.Target, spawn?.UnitId ?? 0, spawn?.EventCode ?? 0,
            source.Position, state.Aim, now + frames * SkillCastEngine.Step, contact, state.Skill.Key, state.Seed)
            { ReleasePin = state.PinUnit() };
        compiledUnits.Add(new(unit, state, state.CurrentSlot, source.SceneId, source.Line, yaw, sight));
    }

    private Target? ResolveUnitActor(ActorRef reference, int scene, byte line, IReadOnlyCollection<OnlinePlayer> peers)
    {
        if (reference.Kind == ActorKind.Player)
        {
            var peer = peers.FirstOrDefault(player => player.AutoId == reference.ObjectId && player.Generation == reference.Generation &&
                player.InWorld && player.CombatHealth > 0 && player.SceneId == scene && player.GzsIndex == line);
            return peer == null ? null : new(peer, null);
        }
        return World.FindNpc(scene, line, reference.ObjectId) is { Alive: true, Actor.IsAlive: true } npc && npc.Generation == reference.Generation
            ? new(null, npc) : null;
    }

    private void PollCompiledUnits(double now, IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        foreach (var scheduled in compiledUnits.ToArray())
        {
            var unit = scheduled.Unit;
            var source = ResolveUnitActor(unit.Source, scheduled.Scene, scheduled.Line, peers);
            var target = unit.Target is { } reference ? ResolveUnitActor(reference, scheduled.Scene, scheduled.Line, peers) : null;
            if (source == null || (unit.Target != null && target == null))
            {
                compiledUnits.Remove(scheduled);
                unit.Dispose();
                continue;
            }
            if (now < unit.Due) continue;
            compiledUnits.Remove(scheduled);
            try
            {
                unit.Settle(now, item =>
                {
                    if (item.Contact is not { } contact || target == null) return;
                    if (source.Player is { } peer)
                        ApplyCompiledPlayerHit(peer, target, scheduled.State, contact, scheduled.Slot, peers, scheduled.Sight, now, deliveries);
                    else if (source.Npc is { } npc && target.Player is { } victim)
                        ApplyCompiledNpcHit(npc, victim, scheduled.State, contact, scheduled.Slot, now, scheduled.Sight, peers, deliveries);
                });
            }
            catch (Exception error) when (IsSkillDataError(error)) { }
        }
    }

    private bool BeginNpcCast(OnlineNpc npc, OnlinePlayer target, int skillId, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        if (BeginCompiledNpc(npc, target, skillId, now, sight, peers, deliveries) is bool compiled) return compiled;
        using var selected = SelectSkills();
        if (selected == null) return false;
        var rules = selected.Rules;
        CastProgram program;
        try
        {
            var groups = npc.Actor.Effects.Values.Where(entry => entry.Deadline > now)
                .Select(entry => (int)entry.Group).ToHashSet();
            program = rules.Compile(skillId, 1, groups, false, NextDraw, npc: true);
            if (!program.RequiresTarget || Vec3F.DistanceXZ(npc.Position, target.Position) >
                program.Reach + rules.ActorRadius(target.Appearance.Model) + rules.ActorRadius(npc.TemplateId)) return false;
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return false;
        }

        double duration = Math.Max(program.Duration, npc.Actor.Profile.CooldownsSeconds.GetValueOrDefault(skillId, 1));
        ushort yaw = (ushort)SkillMotionMath.WorldHeading(npc.Position, target.Position);
        npc.Actor.BusyUntil = now + duration;
        npc.Actor.NextActionAt = now + duration;
        npcCasts[npc] = new(new TimedSkillCast(program, now), target, yaw, npc.ObjectId, now + duration, selected.Retain())
            { SourceGeneration = npc.Generation };
        var packet = new SkillStart((ushort)npc.ObjectId, (ushort)skillId, (ushort)target.AutoId, 0,
            (uint)NextDraw(int.MaxValue), yaw, npc.Position.X, npc.Position.Z, npc.NavId);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
        return true;
    }

    private void AdvanceNpcCast(OnlineNpc npc, NpcCast cast, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var target = cast.Target;
        if (npc.ObjectId != cast.ObjectId || npc.Generation != cast.SourceGeneration || !peers.Contains(target) ||
            new PlayerCombatActor(target).Ref != cast.TargetRef || !target.InWorld || target.SceneId != npc.SceneId ||
            target.GzsIndex != npc.Line || target.CombatHealth <= 0)
        {
            EndNpcCast(npc);
            return;
        }
        bool done = cast.Clock.Advance(now, effect => ApplyNpcEffect(npc, cast, effect, now, sight, peers, deliveries));
        if (done && now >= cast.End) EndNpcCast(npc);
    }

    private bool ApplyNpcEffect(OnlineNpc npc, NpcCast cast, CastEffect effect, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var target = cast.Target;
        switch (effect)
        {
            case CastState state:
                return AddNpcState(npc, state.Group, state.Duration, now, sight, peers, deliveries);
            case CastContact hit:
                if (hit.TravelPerStep > 0)
                {
                    int flightSteps = Math.Max(1, (int)Math.Truncate(Vec3F.DistanceXZ(npc.Position, target.Position) / hit.TravelPerStep));
                    npcProjectiles.Add((npc, new(target, hit, cast.Yaw, cast.ObjectId,
                        now + flightSteps * (WorldClock.StepMs / 1000d), cast.Selection.Retain()) { SourceGeneration = npc.Generation }));
                    return true;
                }
                ResolveNpcHit(npc, target, hit, cast.Yaw, sight, peers, now, deliveries, cast.Selection.Rules);
                return true;
            default:
                return true;
        }
    }

    private void PollNpcProjectiles(double now, double sight, IReadOnlyCollection<OnlinePlayer> peers,
        List<WorldDelivery> deliveries)
    {
        foreach (var (npc, projectile) in npcProjectiles.ToArray())
        {
            bool invalid = npc.ObjectId != projectile.ObjectId || npc.Generation != projectile.SourceGeneration ||
                new PlayerCombatActor(projectile.Target).Ref != projectile.TargetRef || !peers.Contains(projectile.Target) ||
                !npc.Actor.IsAlive || !projectile.Target.InWorld || World.FindNpc(npc.SceneId, npc.Line, npc.ObjectId) != npc ||
                projectile.Target.SceneId != npc.SceneId || projectile.Target.GzsIndex != npc.Line || projectile.Target.CombatHealth <= 0;
            if (!invalid && projectile.Due > now) continue;
            if (!npcProjectiles.Remove((npc, projectile))) continue;
            using var selection = projectile.Selection;
            if (invalid) continue;
            ResolveNpcHit(npc, projectile.Target, projectile.Hit, projectile.Yaw, sight, peers, now, deliveries, selection.Rules, checkRange: false);
        }
    }

    private static void ExpireNpcEffects(OnlineNpc npc, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        if (npc.Actor.Effects.Count == 0) return;
        OnlinePlayer[]? viewers = null;
        foreach (var (serial, entry) in npc.Actor.Effects.ToArray())
        {
            if (now >= entry.Deadline)
            {
                npc.Actor.Effects.Remove(serial);
                viewers ??= NpcViewers(npc, peers, sight).ToArray();
                var packet = new SwordState((ushort)npc.ObjectId, entry.Group, (ushort)serial, Remove: true);
                foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
            }
        }
    }

    private void ResolveNpcHit(OnlineNpc npc, OnlinePlayer target, CastContact hit, ushort yaw,
        double sight, IReadOnlyCollection<OnlinePlayer> peers, double now, List<WorldDelivery> deliveries, IOnlineSkillRules rules,
        bool checkRange = true)
    {
        if (checkRange && (Vec3F.DistanceXZ(npc.Position, target.Position) > hit.Reach + rules.ActorRadius(target.Appearance.Model) ||
            !SkillMotionMath.InArc(npc.Position, target.Position, yaw, hit.Arc))) return;
        if (ReadPlayerSave(target) is not { } save) return;
        int damage;
        try { damage = Math.Min(target.CombatHealth, rules.NpcPhysicalDamage(npc.Actor.Profile.BaseAttack, npc.Level, hit, save)); }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return;
        }
        ApplyNpcDamage(npc, target, damage, now, sight, peers, deliveries);
    }

    private static bool AddNpcState(OnlineNpc npc, ushort group, int duration, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        ushort serial = Enumerable.Range(1, 100).Select(i => (ushort)i).FirstOrDefault(i => !npc.Actor.Effects.ContainsKey(i));
        if (serial == 0) return false;
        npc.Actor.Effects[serial] = (group, now + duration);
        foreach (var viewer in NpcViewers(npc, peers, sight))
            deliveries.Add(new(viewer, new SwordState((ushort)npc.ObjectId, group, serial, Remove: false, Duration: duration)));
        return true;
    }

    private void ApplyNpcDamage(OnlineNpc npc, OnlinePlayer target, int damage, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        damage = DamagePlayer(target, damage, checked((ushort)npc.Spawn.Source.Area));
        if (damage <= 0) return;
        target.LastCombatMs = (long)(now * 1000);
        AddSummonThreat(target, npc);
        if (target.CombatHealth == 0)
        {
            deliveries.AddRange(InterruptPlayerCast(target, peers, sight));
            target.ClearSkillProjectiles();
            World.ClearSummons(target);
            npc.Actor.ThreatTargets.Remove(target.AutoId);
            foreach (var observer in Viewers(target, peers, sight))
                deliveries.Add(new(observer, new CharacterDeath((ushort)target.AutoId)));
        }
        deliveries.Add(new(target, new PlayerAttribute(PlayerAttributeIds.Health, target.CombatHealth)));
        var packet = new CombatValue((ushort)target.AutoId, (uint)damage, 3);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
    }

    private static IEnumerable<OnlinePlayer> NpcViewers(OnlineNpc npc, IReadOnlyCollection<OnlinePlayer> peers,
        double sight) => peers.Where(peer => peer.SceneId == npc.SceneId && peer.GzsIndex == npc.Line && peer.VisibleNpcs.Contains(npc.ObjectId) &&
        Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight);
}
