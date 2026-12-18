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
        private readonly long? generation = Player?.Generation ?? Npc?.Generation;
        public Vec3F Position => Player?.Position ?? Npc!.Position;
        public CombatActor Actor => Player is { } player ? new PlayerCombatActor(player) : new NpcCombatActor(Npc!);
        public bool Present(OnlinePlayer source) => Player is { InWorld: true, CombatHealth: > 0 }
            ? Player.AutoId == playerId && Player.Generation == generation && Player.SharesScene(source)
            : Npc is { Actor.IsAlive: true } && Npc.ObjectId == npcObjectId && Npc.Generation == generation && Npc.SceneId == source.SceneId && Npc.Line == source.GzsIndex;
    }

    internal sealed record OnlineCast(TimedSkillCast? Clock, int Scene, ushort Skill, double Sight, Target? Target, uint Seed,
        SkillSelection Selection, ActiveCastState? Compiled = null, ActorRef? Source = null, bool AllowsMovement = false);
    internal sealed record SkillApproach(CastIntent Request, Target Target, GroundMotion Motion,
        RefreshPlacement Destination, double Sight, SkillSelection Selection);
    internal sealed record ProjectileImpact(Target Target, CastContact Hit, ushort Skill, ushort Yaw, int Scene, double Due,
        double Sight, SkillSelection Selection, long SourceGeneration);

    internal sealed class SkillSelection(IOnlineSkillRules? rules, IDisposable? lease) : IDisposable
    {
        private int count = 1;
        public IOnlineSkillRules Rules => rules ?? throw new InvalidOperationException();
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
    private SkillCatalog? skillCatalog;
    private float metresPerYard;
    private readonly Dictionary<SkillKey, CompiledSkill?> compiledSkills = [];
    private readonly Dictionary<int, bool> mobileSkills = [];
    private SceneRules? compiledStats;
    private NpcDefinitions? compiledNpcs;
    public string? SkillModule { get; set; }
    internal WorldModules? ModuleCatalog { get; set; }

    internal IOnlineSkillRules? Rules => onlineSkills;
    public void ConfigureSkills(IOnlineSkillRules rules) => onlineSkills = rules;

    public void ConfigureSkillCatalog(SkillCatalog catalog, float metresPerYard)
    {
        ArgumentNullException.ThrowIfNull(catalog);
        if (!float.IsFinite(metresPerYard) || metresPerYard <= 0) throw new ArgumentOutOfRangeException(nameof(metresPerYard));
        skillCatalog = catalog;
        this.metresPerYard = metresPerYard;
        compiledSkills.Clear();
        mobileSkills.Clear();
    }

    internal void ConfigureCompiledDamage(ResourceCatalog catalog)
    {
        compiledStats = new(catalog);
        compiledNpcs = new(catalog);
    }

    private bool AllowsMobileSkill(int skillId)
    {
        if (skillCatalog is not { } catalog) return false;
        if (mobileSkills.TryGetValue(skillId, out bool allows)) return allows;
        const int mobileCastColumn = 25;
        foreach (int table in SkillCatalog.GroupTables)
        {
            if (!catalog.TryGetDefinition(table, skillId, out var definition) || definition == null) continue;
            allows = definition.Group.Length > mobileCastColumn && definition.Group[mobileCastColumn] == "1";
            break;
        }
        return mobileSkills[skillId] = allows;
    }

    private (CompiledSkill? Skill, ISkillBehavior? Behavior, ModuleLease? Lease, bool LegacyOverride) SelectCompiled(SkillKey key)
    {
        if (SkillModule != null && ModuleCatalog?.Acquire(SkillModule) is { } lease)
        {
            bool transferred = false;
            try
            {
                if (lease.Manifest.Domain == ModuleDomain.Skill && lease.Manifest.ContractVersion == 2 &&
                    lease.Module is ISkillModuleV2 module && module.Skills.TryGetValue(key, out var skill))
                {
                    var behavior = module.GetBehavior(key);
                    transferred = true;
                    return (skill, behavior, lease, false);
                }
                if (lease.Manifest.Domain == ModuleDomain.Skill && lease.Module is IOnlineSkillRules)
                    return (null, null, null, true);
            }
            finally { if (!transferred) lease.Dispose(); }
        }
        if (skillCatalog is not { } catalog) return default;
        if (!compiledSkills.TryGetValue(key, out var cached))
        {
            try { cached = catalog.CompileRanks([key], metresPerYard)[key]; }
            catch (Exception error) when (IsSkillDataError(error)) { cached = null; }
            if (cached is { Methods.IsDefaultOrEmpty: true }) cached = null;
            compiledSkills[key] = cached;
        }
        return (cached, null, null, false);
    }

    private static bool NeedsLegacyUnitContact(CompiledSkill skill) => skill.Methods.Any(method =>
        method.Events.OfType<CompiledSpawnUnit>().Any(unit => unit.Flight != null) &&
        !method.Events.OfType<CompiledContact>().Any(contact => contact.Flight != null));

    private static bool IsSkillDataError(Exception error) => error is InvalidDataException or InvalidOperationException or
        KeyNotFoundException or FormatException or OverflowException or ArgumentException;

    private static long WorldFrame(double now) => (long)Math.Floor(now / SkillCastEngine.Step);

    private IReadOnlyList<WorldDelivery> BeginCompiledCast(OnlinePlayer peer, WorldSkillTaskCommand request,
        IReadOnlyCollection<OnlinePlayer> peers, double sight, double now, BufferedCast? buffered = null)
    {
        if (!peer.InWorld) return [];
        var fallback = new CastIntent(request.SkillId, request.TargetId);
        if (skillCatalog == null && SkillModule == null) return BeginOnlineCast(peer, fallback, peers, sight, now);
        if (peer.CombatHealth <= 0 || peer.DeadAreaId != 0) return RejectSkill(peer, request.SkillId, "caster is dead");
        if (ReadPlayerSave(peer) is not { } save) return [];
        int rank = SavedSkills.ReadPlayerSkills(save).GetValueOrDefault(request.SkillId);
        if (rank <= 0) return RejectSkill(peer, request.SkillId, "skill not learned");
        var (skill, behavior, lease, _) = SelectCompiled(new(request.SkillId, rank));
        if (skill == null || (lease == null && onlineSkills != null && NeedsLegacyUnitContact(skill)))
            return BeginOnlineCast(peer, fallback, peers, sight, now);
        ActiveCastState? pending = null;
        try
        {
            if (skill.Methods.FirstOrDefault(method => method.Slot == skill.EntrySlot) is not { } entry)
                return RejectSkill(peer, request.SkillId, "entry method unavailable");
            if (peer.OnlineCast is { Compiled: null } legacy)
                return legacy.Skill == request.SkillId ? [] : RejectSkill(peer, request.SkillId, "another cast is active", SkillRejection.Busy);

            var player = peers.FirstOrDefault(candidate => candidate != peer && candidate.AutoId == request.TargetId &&
                candidate.InWorld && candidate.SharesScene(peer) && Vec3F.DistanceXZ(peer.Position, candidate.Position) <= sight);
            var npc = FindVisibleNpc(peer, request.TargetId, sight);
            if (player != null && Hostile?.Invoke(peer, player) == false || npc?.Summoner == peer || npc is { Attackable: false })
                return RejectSkill(peer, request.SkillId, "friendly or non-combat target");
            bool needsTarget = entry.Events.OfType<CompiledContact>().Any(contact => contact.Mode is 0 or 1) ||
                entry.Jumps.Any(jump => jump.Mode == 5);
            Target? target = player != null || npc != null ? new(player, npc) : null;
            CombatActor? targetActor = target?.Actor;
            if (buffered != null && targetActor?.Ref != buffered.Target) return [];
            if (needsTarget && target == null)
                return RejectSkill(peer, request.SkillId, "target unavailable", SkillRejection.TargetUnavailable);
            using var equipmentRules = SelectSkills();
            var rules = equipmentRules?.Rules;
            if (skill.WeaponFlags != 0 && rules != null && !rules.HasWeapons(save, skill.WeaponFlags))
                return RejectSkill(peer, request.SkillId, "required equipment missing");
            if (target != null && entry.ReachMetres > 0 && Vec3F.DistanceXZ(peer.Position, target.Position) >
                entry.ReachMetres + (rules == null ? 0 : TargetRadii(rules, peer, target)))
            {
                if (skill.AutoApproach && lease == null && rules != null && peer.OnlineCast == null)
                    return BeginOnlineCast(peer, fallback, peers, sight, now);
                return RejectSkill(peer, request.SkillId, "target out of cast range", SkillRejection.OutOfRange);
            }

            var source = new PlayerCombatActor(peer);
            var aim = target != null ? new CastAim(target.Position, target.Npc?.NavId ?? target.Player!.AreaId) :
                request.AimNavigation != 0 ? new CastAim(new(request.AimXyz.X, request.AimXyz.Y, request.AimXyz.Z), request.AimNavigation) :
                new CastAim(peer.Position, peer.AreaId);
            bool mobile = AllowsMobileSkill(request.SkillId);
            pending = new(skill, now, 0, targetActor?.Ref, aim, behavior, lease) { AllowsMovement = mobile };
            lease = null;
            if (SkillCastEngine.Validate(pending, source, targetActor, WorldFrame(now)) is { } rejection)
                return RejectSkill(peer, request.SkillId, rejection);

            var cooldownKey = (peer.CharacterId, skill.CooldownGroup);
            long nowMs = (long)(now * 1000);
            bool continuation = peer.OnlineCast?.Compiled is { Continuation: not null } active && active.Skill.Key == skill.Key;
            if (peer.OnlineCast?.Compiled is { } current)
            {
                var previous = current.Buffered;
                var incoming = SkillCastEngine.TryHandleIncoming(current, entry, request, targetActor?.Ref, now);
                if (incoming == IncomingCastResult.RejectBusy)
                    return RejectSkill(peer, request.SkillId, "another cast is active", SkillRejection.Busy);
                if (incoming == IncomingCastResult.Buffered)
                {
                    long boundary = (long)((current.MethodStartTime + current.Method.Frames * SkillCastEngine.Step) * 1000);
                    if (!continuation && skill.CooldownSeconds > 0 && cooldownUntilMs.GetValueOrDefault(cooldownKey) > Math.Max(nowMs, boundary))
                    {
                        current.Buffered = previous;
                        return RejectSkill(peer, request.SkillId, "cooldown active");
                    }
                    return [];
                }
            }
            if (skill.CooldownSeconds > 0 && cooldownUntilMs.GetValueOrDefault(cooldownKey) > nowMs)
                return RejectSkill(peer, request.SkillId, "cooldown active");
            if (!TryPayPlayer(peer, entry.Costs, null))
                return RejectSkill(peer, request.SkillId, "insufficient resources");

            uint seed = (uint)NextDraw(int.MaxValue);
            pending.Seed = seed;
            SkillCastEngine.Enter(pending, source, targetActor, WorldFrame(now));
            var deliveries = InterruptPlayerCast(peer, peers, sight).ToList();
            if (target != null && Vec3F.DistanceXZ(peer.Position, aim.Position) > 0)
            {
                peer.Yaw = (ushort)SkillMotionMath.WorldHeading(peer.Position, aim.Position);
                foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, new Facing((ushort)peer.AutoId, peer.Yaw)));
            }
            if (!mobile) peer.StopWalk();
            peer.OnlineCast = new(null, peer.SceneId, request.SkillId, sight, target, seed, new(null, pending), pending, source.Ref, mobile);
            pending = null;
            var packet = CompiledStart(source.Ref, skill.Key, targetActor?.Ref, aim, seed, peer.Yaw, 0,
                request.TargetId == peer.AutoId ? (ushort)peer.AutoId : (ushort)0);
            foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, packet));
            if (skill.CooldownSeconds > 0)
            {
                cooldownUntilMs[cooldownKey] = nowMs + 1000L * skill.CooldownSeconds;
                deliveries.Add(new(peer, new SkillCooldown(true, skill.CooldownGroup, (uint)skill.CooldownSeconds, (uint)skill.CooldownSeconds)));
            }
            return deliveries;
        }
        catch (Exception error) when (IsSkillDataError(error)) { return RejectSkill(peer, request.SkillId, error.Message); }
        finally { pending?.Dispose(); lease?.Dispose(); }
    }

    private static SkillStart CompiledStart(ActorRef source, SkillKey skill, ActorRef? target, CastAim aim,
        uint seed, ushort yaw, byte method, ushort fallbackTarget = 0) =>
        new((ushort)source.ObjectId, (ushort)skill.SkillId, target is { } reference ? (ushort)reference.ObjectId : fallbackTarget,
            method, seed, yaw, aim.Position.X, aim.Position.Z, aim.Navigation);

    private static int AttributeFor(SkillResource resource) => resource switch
    {
        SkillResource.Health => PlayerAttributeIds.Health,
        SkillResource.Mana => PlayerAttributeIds.Mana,
        SkillResource.Rage => PlayerAttributeIds.Rage,
        SkillResource.Stamina => PlayerAttributeIds.CurrentStamina,
        _ => throw new ArgumentOutOfRangeException(nameof(resource))
    };

    private static int ReadCastResource(OnlinePlayer player, int attribute) => attribute switch
    {
        PlayerAttributeIds.Health => player.CombatHealth,
        PlayerAttributeIds.Mana => player.CombatMana,
        PlayerAttributeIds.Rage => player.CombatRage,
        PlayerAttributeIds.CurrentStamina => player.CombatStamina,
        _ => throw new ArgumentOutOfRangeException(nameof(attribute))
    };

    private static bool IsCombatResource(int attribute) => attribute is PlayerAttributeIds.Health or PlayerAttributeIds.Mana or
        PlayerAttributeIds.Rage or PlayerAttributeIds.CurrentStamina;

    private static int ReadLegacyCastResource(OnlinePlayer player, byte[] save, int attribute) => IsCombatResource(attribute)
        ? ReadCastResource(player, attribute) : PlayerAttributes.Read(save).GetValueOrDefault(attribute);

    private static void SetCastResource(OnlinePlayer player, int attribute, int value, List<WorldDelivery> deliveries)
    {
        switch (attribute)
        {
            case PlayerAttributeIds.Health: player.CombatHealth = value; break;
            case PlayerAttributeIds.Mana: player.CombatMana = value; break;
            case PlayerAttributeIds.Rage: player.CombatRage = value; break;
            case PlayerAttributeIds.CurrentStamina: player.CombatStamina = value; break;
            default: throw new ArgumentOutOfRangeException(nameof(attribute));
        }
        player.MarkVitalsDirty();
        deliveries.Add(new(player, new PlayerAttribute((ushort)attribute, value)));
    }

    internal static bool TryPayPlayer(OnlinePlayer player, IReadOnlyList<SkillCost> costs, List<WorldDelivery>? deliveries)
    {
        var changes = new List<(int Attribute, int Value)>();
        foreach (var group in costs.GroupBy(cost => cost.Resource))
        {
            int attribute = AttributeFor(group.Key);
            long amount = group.Sum(cost => (long)cost.Amount);
            long remaining = ReadCastResource(player, attribute) - amount;
            if (remaining < (group.Key == SkillResource.Health ? 1 : 0) || remaining > int.MaxValue) return false;
            if (amount != 0) changes.Add((attribute, (int)remaining));
        }
        if (deliveries != null)
            foreach (var (attribute, value) in changes) SetCastResource(player, attribute, value, deliveries);
        return true;
    }

    private static byte[] WithCombatVitals(OnlinePlayer player, byte[] save) => SavedPlayerState.UpdateAttributes(save,
        new Dictionary<int, int>
        {
            [PlayerAttributeIds.Health] = player.CombatHealth,
            [PlayerAttributeIds.Mana] = player.CombatMana,
            [PlayerAttributeIds.Rage] = player.CombatRage,
            [PlayerAttributeIds.CurrentStamina] = player.CombatStamina
        });

    private int DamagePlayer(OnlinePlayer player, int damage, ushort area)
    {
        int lost = Math.Clamp(damage, 0, Math.Max(0, player.CombatHealth));
        if (lost == 0) return 0;
        if (lost == player.CombatHealth)
        {
            if (ReadPlayerState(player) is not { } snapshot) return 0;
            var save = WithCombatVitals(player, controlPlane.Materialize(snapshot));
            lost = player.TakeDamage(lost, area, save, blob => WritePlayerSave(snapshot, blob));
        }
        else player.CombatHealth -= lost;
        player.MarkVitalsDirty();
        return lost;
    }

    private void AdvanceCompiledPlayer(OnlinePlayer peer, OnlineCast cast, IReadOnlyCollection<OnlinePlayer> peers,
        double now, List<WorldDelivery> deliveries)
    {
        var state = cast.Compiled!;
        var source = new PlayerCombatActor(peer);
        var target = cast.Target;
        if (cast.Source != source.Ref || cast.Scene != peer.SceneId ||
            (target != null && (!TargetStillRegistered(target, peers) ||
                (!target.Present(peer) && !(target.Player?.SharesScene(peer) == true && target.Actor.IsDown)))))
        {
            deliveries.AddRange(InterruptPlayerCast(peer, peers, cast.Sight));
            return;
        }
        var viewers = Viewers(peer, peers, cast.Sight).ToArray();
        CastAdvanceResult result;
        try
        {
            result = SkillCastEngine.Advance(state, source, target?.Actor, WorldFrame(now), now, NextDraw,
                costs => TryPayPlayer(peer, costs, deliveries),
                effect => ApplyCompiledPlayerEffect(peer, state, target, effect, now, cast.Sight, viewers, peers, deliveries),
                slot =>
                {
                    var packet = CompiledStart(source.Ref, state.Skill.Key, state.Target, state.Aim!.Value,
                        state.Seed, peer.Yaw, SkillCastEngine.WireMethod(slot));
                    foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
                });
        }
        catch (Exception error) when (IsSkillDataError(error)) { result = CastAdvanceResult.Interrupted; }
        if (result == CastAdvanceResult.Running) return;
        if (result == CastAdvanceResult.Interrupted)
        {
            deliveries.AddRange(InterruptPlayerCast(peer, peers, cast.Sight));
            return;
        }
        var buffered = state.Buffered;
        peer.OnlineCast = null;
        if (buffered != null) deliveries.AddRange(BeginCompiledCast(peer, buffered.Request, peers, cast.Sight, now, buffered));
    }

    private bool TargetStillRegistered(Target target, IReadOnlyCollection<OnlinePlayer> peers) =>
        target.Player is { } player ? player.InWorld && peers.Contains(player) :
        target.Npc is { } npc && World.FindNpc(npc.SceneId, npc.Line, npc.ObjectId) == npc;

    private bool ApplyCompiledPlayerEffect(OnlinePlayer peer, ActiveCastState state, Target? target, CompiledSkillEvent effect,
        double now, double sight, IReadOnlyList<OnlinePlayer> viewers, IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var source = new PlayerCombatActor(peer);
        switch (effect)
        {
            case CompiledRage rage:
                return ChangeSkillRage(peer, rage.Amount, viewers, deliveries);
            case CompiledState buff when buff.Mode is 0 or 3:
                return AddSkillState(peer, new(0, buff.Group, buff.DurationSeconds, buff.IntervalSeconds, buff.RagePerPulse),
                    now, viewers, deliveries);
            case CompiledDispel dispel when dispel.Value > 0:
                foreach (ushort serial in peer.ActiveStates.Where(pair => pair.Value.Group == dispel.Value).Select(pair => pair.Key).ToArray())
                    deliveries.AddRange(HandleCancelState(peer, serial, peers, sight));
                break;
            case CompiledSummon:
                if (ReadPlayerSave(peer) is { } save) SpawnSummon(peer, (ushort)state.Skill.Key.SkillId, now, save);
                break;
            case CompiledContact contact when target != null && target.Present(peer):
                if (!InContactRange(source.Position, target.Position, peer.Yaw, contact,
                    onlineSkills == null ? 0 : TargetRadii(onlineSkills, peer, target))) break;
                if (contact.Flight != null) ScheduleUnit(state, source, contact, null, peer.Yaw, sight, now);
                else ApplyCompiledPlayerHit(peer, target, state, contact, state.CurrentSlot, peers, sight, now, deliveries);
                break;
            case CompiledSpawnUnit spawn:
                ScheduleUnit(state, source, null, spawn, peer.Yaw, sight, now);
                break;
        }
        return true;
    }

    private static bool InContactRange(Vec3F origin, Vec3F target, ushort yaw, CompiledContact contact, float radii) =>
        Vec3F.DistanceXZ(origin, target) <= contact.ReachMetres + radii && SkillMotionMath.InArc(origin, target, yaw, contact.ArcDegrees);

    private void ApplyCompiledPlayerHit(OnlinePlayer peer, Target target, ActiveCastState state, CompiledContact contact,
        int slot, IReadOnlyCollection<OnlinePlayer> peers, double sight, double now, List<WorldDelivery> deliveries)
    {
        var source = new PlayerCombatActor(peer);
        int damage = CompiledDamage(peer, null, target, contact);
        var hit = SkillCastEngine.Hit(state, source, target.Actor, WorldFrame(now), new(damage, 0), slot);
        ApplyOnlineHit(peer, target, hit.Damage, peers, sight, now, deliveries);
        if (target.Player is { CombatHealth: > 0 } player && hit.Healing > 0)
        {
            int value = (int)Math.Min((long)player.CombatHealth + hit.Healing, Math.Max(player.CombatHealth, player.MaxHealth));
            if (value != player.CombatHealth) SetCastResource(player, PlayerAttributeIds.Health, value, deliveries);
        }
    }

    private int CompiledDamage(OnlinePlayer? player, OnlineNpc? npc, Target target, CompiledContact contact)
    {
        bool spell = contact.DamageKind == SkillDamageKind.Spell;
        var strike = new Strike(spell, contact.Flat, contact.Percent, 100);
        AttackStats attack;
        byte[]? sourceSave = player == null ? null : ReadPlayerSave(player);
        var targetSave = target.Player == null ? null : ReadPlayerSave(target.Player);
        if (!spell && onlineSkills is { } rules)
        {
            var legacy = new CastContact(0, contact.ReachMetres, contact.Flat, contact.Percent, Arc: contact.ArcDegrees);
            if (player != null && sourceSave != null)
                return ApplyCompiledCritical(DamageFor(rules, player, target, legacy, WithCombatVitals(player, sourceSave), clock()),
                    spell, sourceSave, targetSave);
            if (npc != null && targetSave != null)
                return rules.NpcPhysicalDamage(npc.Actor.Profile.BaseAttack, npc.Level, legacy, targetSave);
        }
        if (compiledStats is { } stats && player != null && sourceSave != null)
            attack = AttackStats.Read(WithCombatVitals(player, sourceSave), stats);
        else if (npc != null)
        {
            int level = npc.Level;
            var factors = compiledStats?.DamageFactors(level) ?? ((ushort)1, (ushort)1);
            uint power = (uint)Math.Max(0, npc.Actor.Profile.BaseAttack);
            attack = new((ushort)level, power, power, factors.Item1, factors.Item2);
        }
        else attack = new(1, 0, 0, 1, 1);

        (uint Defense, uint Resistance) defense = default;
        if (target.Npc is { } victim && compiledNpcs is { } definitions) defense = definitions.Defenses(victim.TemplateId);
        else if (targetSave != null)
        {
            const int toughnessAttribute = 6;
            var equipment = compiledStats is { } rulesForGear ? EquipmentRuntime.FlatEquipmentAttributes(rulesForGear.Row, targetSave) : null;
            int toughness = PlayerAttributes.Read(targetSave).GetValueOrDefault(toughnessAttribute) + (equipment?.GetValueOrDefault(3) ?? 0);
            defense = ((uint)Math.Max(0, 2 * toughness + (equipment?.GetValueOrDefault(15) ?? 0)), (uint)Math.Max(0, 4 * toughness));
        }
        return ApplyCompiledCritical(SkillDamage.Calculate(strike, attack, defense), spell, sourceSave, targetSave);
    }

    private int ApplyCompiledCritical(int damage, bool spell, byte[]? source, byte[]? target)
    {
        if (damage <= 0 || source == null || compiledStats is not { } stats) return damage;
        var gear = EquipmentRuntime.FlatEquipmentAttributes(stats.Row, source);
        int[] primaries = [gear.GetValueOrDefault(0), gear.GetValueOrDefault(1), gear.GetValueOrDefault(2)];
        int toughness = target == null ? 0 : PlayerAttributes.Read(target).GetValueOrDefault(6);
        return new CriticalRoll(NextDraw).Player(damage, spell ? 18 : 17, PlayerAttributes.Read(source), primaries,
            static (_, _) => 0, default, new CriticalTarget(Math.Max(0, 4 * toughness)));
    }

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
            if (ReadLegacyCastResource(peer, save, cost.Key) < cost.Sum(x => x.Amount))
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
            program.RequiresTarget ? target : null, seed, selected.Retain(), AllowsMovement: AllowsMobileSkill(request.SkillId));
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
            deliveries.AddRange(InterruptPlayerCast(peer, peers, sightRadius));
            peer.ClearSkillProjectiles();
            peer.SkillRageStates.Clear();
            return;
        }
        AdvanceSkillApproach(peer, peers, now, deliveries);
        foreach (var impact in peer.SkillProjectiles.ToArray())
        {
            bool valid = peer.Generation == impact.SourceGeneration && peer.SceneId == impact.Scene &&
                impact.Target.Present(peer) && TargetStillRegistered(impact.Target, peers);
            if (valid && impact.Due > now) continue;
            if (!peer.SkillProjectiles.Remove(impact)) continue;
            using var selection = impact.Selection;
            if (!valid || ReadPlayerSave(peer) is not { } save) continue;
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
        if (peer.OnlineCast is { Compiled: not null } compiled)
            AdvanceCompiledPlayer(peer, compiled, peers, now, deliveries);
        else if (peer.OnlineCast is { } cast)
        {
            var target = cast.Target;
            var viewers = Viewers(peer, peers, cast.Sight).ToArray();
            bool valid = peer.SceneId == cast.Scene && (target == null || target.Present(peer) && TargetStillRegistered(target, peers));
            if (!valid)
            {
                deliveries.AddRange(InterruptPlayerCast(peer, peers, cast.Sight));
                return;
            }
            bool ended = cast.Clock!.Advance(now, effect =>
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
                    int value = ReadLegacyCastResource(peer, save, cost.Attribute) - cost.Amount;
                    if (value < 0) return false;
                    if (IsCombatResource(cost.Attribute)) SetCastResource(peer, cost.Attribute, value, deliveries);
                    else
                    {
                        WritePlayerSave(snapshot, SavedPlayerState.UpdateAttributes(WithCombatVitals(peer, save),
                            new Dictionary<int, int> { [cost.Attribute] = value }));
                        deliveries.Add(new(peer, new PlayerAttribute((ushort)cost.Attribute, value)));
                    }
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
                            cast.Selection.Retain(), peer.Generation));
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
        peer.MarkTimingDirty();
        if (state.Interval > 0 && state.Rage != 0)
            peer.SkillRageStates[serial] = new(state.Group, now + state.Interval, end, state.Interval, state.Rage);
        var packet = new SwordState((ushort)peer.AutoId, state.Group, serial, Remove: false, Duration: state.Duration);
        foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
        return true;
    }

    private bool ChangeSkillRage(OnlinePlayer peer, long amount, IEnumerable<OnlinePlayer> viewers,
        List<WorldDelivery> deliveries)
    {
        if (ReadPlayerSave(peer) is not { } save) return false;
        var attributes = PlayerAttributes.Read(save);
        if (attributes.GetValueOrDefault(PlayerAttributeIds.ResourceKind) != 2 || peer.CombatHealth <= 0) return true;
        const int rageLimit = 14;
        if (!attributes.TryGetValue(rageLimit, out int cap)) return false;
        int value = (int)Math.Clamp((long)peer.CombatRage + amount, 0, Math.Max(0, cap));
        if (value == peer.CombatRage) return true;
        SetCastResource(peer, PlayerAttributeIds.Rage, value, deliveries);
        var ratio = new ActorRatio((ushort)peer.AutoId, 10, (ushort)(value * 100L / Math.Max(1, cap)));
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
            int lost = DamagePlayer(player, damage, 0);
            if (lost == 0) return;
            player.LastCombatMs = peer.LastCombatMs;
            deliveries.Add(new(player, new PlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            deliveries.Add(new(player, new FightStatus((ushort)player.AutoId, true)));
            deliveries.Add(new(peer, peer.UsesNativeWorldFeatures
                ? new CombatValue((ushort)player.AutoId, (uint)lost, 5)
                : new PlayerAttribute(PlayerAttributeIds.Health, player.CombatHealth)));
            if (player.CombatHealth == 0)
            {
                deliveries.AddRange(InterruptPlayerCast(player, viewers, sight));
                player.ClearSkillProjectiles();
                World.ClearSummons(player);
                foreach (var observer in viewers.Where(v => v == player || (v.InWorld && v.SharesScene(player) && Vec3F.DistanceXZ(v.Position, player.Position) <= sight)))
                    deliveries.Add(new(observer, new CharacterDeath((ushort)player.AutoId)));
            }
            return;
        }
        var npc = target.Npc!;
        if (!npc.Actor.IsAlive || damage <= 0) return;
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
