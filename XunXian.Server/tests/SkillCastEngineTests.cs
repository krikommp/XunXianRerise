using System.Collections.Immutable;
using XunXian.Core;
using XunXian.Gameplay.Skills;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;
using XunXian.Scripting.Modules;

namespace Server;

static class SkillCastEngineTests
{
    private const ushort Skill = 901;
    private static readonly SkillEventTime Start = new(SkillEventAnchor.MethodStart, 0);
    private static readonly SkillEventTime End = new(SkillEventAnchor.MethodEnd, 0);

    private static WorldSkillTaskCommand Request(ushort skill = Skill) => new(skill, 0, default, 0, default, 0, 0);

    private static CompiledMethod Method(int slot = 0, uint flags = 0, int? next = null,
        SkillEventTime? payment = null, ImmutableArray<SkillCost> costs = default,
        ImmutableArray<CompiledSkillEvent> events = default, ImmutableArray<SkillJump> jumps = default) =>
        new(slot, slot, flags, 4, 0, 0, 10, next, payment,
            costs.IsDefault ? [] : costs, events.IsDefault ? [] : events, jumps.IsDefault ? [] : jumps);

    private static CompiledSkill Graph(params CompiledMethod[] methods) => new(new(Skill, 1), 0, 0, 0, 0, 0, false, [.. methods], []);

    private sealed class Actor(bool hasState = false, bool down = false) : CombatActor
    {
        public ActorRef Ref => new(ActorKind.Player, 1, 42);
        public int SceneId => 1;
        public byte Line => 0;
        public Vec3F Position => default;
        public int Career => 0;
        public bool IsAlive => true;
        public bool IsDown => down;
        public int Health => 100;
        public int Mana => 100;
        public int Rage => 0;
        public int Stamina => 0;
        public ICareerState CareerState { get; } = new CareerStateBag();
        public bool HasState(int group) => hasState && group == 19;
    }

    private sealed class Behavior(List<string> trace) : ISkillBehavior
    {
        public string? Rejection { get; set; }
        public string? OnValidate(SkillHookContext context) { trace.Add("validate"); return Rejection; }
        public void OnMethodEnter(SkillHookContext context) => trace.Add($"enter:{context.MethodSlot}");
        public void OnPaid(SkillHookContext context) => trace.Add("paid");
        public void OnRelease(SkillHookContext context) => trace.Add("release");
        public SkillHitResult OnHit(SkillHookContext context, SkillHitResult proposed) => proposed with { Damage = proposed.Damage * 2 };
    }

    private sealed class Module : IWorldModule
    {
        public WorldModuleManifest Manifest { get; } = new("test-skill", new(1, 0), ModuleDomain.Skill, 2);
        public void Validate() { }
        public IModuleExecution Start(ModuleInvocation invocation) => throw new NotSupportedException();
        public void Dispose() { }
    }

    [Test]
    static void payment_is_atomic_and_fallthrough_resets_the_segment()
    {
        double end = 4 * SkillCastEngine.Step;
        var source = new Actor();
        var player = new OnlinePlayer { CombatHealth = 25, CombatMana = 9, CombatStamina = 1 };
        var payment = ImmutableArray.Create(new SkillCost(SkillResource.Mana, 6), new SkillCost(SkillResource.Stamina, 2));
        var graph = Graph(Method(next: 2, costs: payment, events: [new CompiledRage(End, 0, 1)]), Method(2));
        var messages = new List<WorldDelivery>();
        using var denied = new ActiveCastState(graph, 0, 123);
        CastAdvanceResult Tick(ActiveCastState cast, double time, Action<int> jump) => SkillCastEngine.Advance(cast,
            source, null, 10, time, _ => 0, costs => OnlineCombat.TryPayPlayer(player, costs, messages),
            _ => { Check.True(cast.Paid); return true; }, jump);

        Check.Equal(CastAdvanceResult.Running, Tick(denied, end / 2, _ => throw new Exception()));
        Check.Equal(CastAdvanceResult.Interrupted, Tick(denied, end, _ => throw new Exception()));
        Check.Equal(9, player.CombatMana);
        Check.Equal(1, player.CombatStamina);
        Check.Equal(0, messages.Count);

        player.CombatStamina = 3;
        using var allowed = new ActiveCastState(graph, 0, 123);
        byte method = 0;
        Check.Equal(CastAdvanceResult.Running, Tick(allowed, end, slot => method = SkillCastEngine.WireMethod(slot)));
        Check.Equal((byte)0x82, method);
        Check.Equal(2, allowed.CurrentSlot);
        Check.Equal(end, allowed.MethodStartTime);
        Check.True(!allowed.Paid);
        Check.Equal(0, allowed.NextEventCursor);
        Check.Equal(3, player.CombatMana);
        Check.Equal(1, player.CombatStamina);
        Check.Equal(CastAdvanceResult.Finished, Tick(allowed, 2 * end, _ => throw new Exception()));
    }

    [Test]
    static void jumps_are_ordered_and_evaluate_conditions_at_release()
    {
        foreach (var (mode, operand, hasState, down, sample, jumps) in new[]
        {
            (0, 0, false, false, 0, true), (1, 19, true, false, 0, true), (1, 19, false, false, 0, false),
            (5, 0, false, true, 0, true), (5, 0, false, false, 0, false),
            (8, 40, false, false, 39, true), (8, 40, false, false, 40, false)
        })
        {
            var trace = new List<int>();
            using var cast = new ActiveCastState(Graph(Method(payment: Start,
                events: [new CompiledRage(Start, 2, 2), new CompiledRage(Start, 0, 0)],
                jumps: [new(Start, 1, mode, operand, 3)]), Method(3)), 0, 0);
            var result = SkillCastEngine.Advance(cast, new Actor(hasState), new Actor(down: down), 0,
                4 * SkillCastEngine.Step, max => { Check.Equal(100, max); return sample; }, _ => true,
                effect => { trace.Add(effect.Order); return true; }, slot => trace.Add(SkillCastEngine.WireMethod(slot)));
            Check.Equal(jumps ? CastAdvanceResult.Running : CastAdvanceResult.Finished, result);
            Check.True(trace.SequenceEqual(jumps ? new[] { 0, 0x83 } : new[] { 0, 2 }));
        }
    }

    [Test]
    static void incoming_break_bits_and_single_slot_buffer_match_the_reference()
    {
        const ushort other = Skill + 1;
        using var outgoing = new ActiveCastState(Graph(Method()), 0, 0);
        Check.Equal(IncomingCastResult.InterruptNow, SkillCastEngine.TryHandleIncoming(outgoing, Method(flags: SkillCastEngine.CanBreakOther), Request(other), null, 0));
        Check.Equal(IncomingCastResult.RejectBusy, SkillCastEngine.TryHandleIncoming(outgoing, Method(flags: SkillCastEngine.CanBreakOther), Request(), null, 0));
        Check.Equal(IncomingCastResult.RejectBusy, SkillCastEngine.TryHandleIncoming(outgoing, Method(), Request(other), null, 0));
        using var breakable = new ActiveCastState(Graph(Method(flags: SkillCastEngine.BreakableByOther | SkillCastEngine.ClearLastSkill)), 0, 0);
        Check.Equal(IncomingCastResult.InterruptNow, SkillCastEngine.TryHandleIncoming(breakable, Method(), Request(other), null, 0));
        Check.Equal(IncomingCastResult.RejectBusy, SkillCastEngine.TryHandleIncoming(breakable, Method(), Request(), null, 0));
        using var buffer = new ActiveCastState(Graph(Method(flags: SkillCastEngine.ClearLastSkill)), 0, 0);
        Check.Equal(IncomingCastResult.Buffered, SkillCastEngine.TryHandleIncoming(buffer, Method(), Request(), null, 1));
        Check.Equal(IncomingCastResult.Buffered, SkillCastEngine.TryHandleIncoming(buffer, Method(), Request(other), null, 2));
        Check.Equal(other, buffer.Buffered!.Request.SkillId);
        Check.Equal(2d, buffer.Buffered.QueuedAt);
    }

    [Test]
    static void continuation_waits_for_matching_input_and_behavior_hooks_run()
    {
        var trace = new List<string>();
        var behavior = new Behavior(trace) { Rejection = "denied" };
        var actor = new Actor();
        using var cast = new ActiveCastState(Graph(Method(payment: Start,
            events: [new CompiledRage(Start, 1, 1)], jumps: [new(End, 2, 7, 0, 4)]), Method(4)), 0, 1, behavior: behavior);
        Check.Equal("denied", SkillCastEngine.Validate(cast, actor, null, 0));
        behavior.Rejection = null;
        Check.Equal<string?>(null, SkillCastEngine.Validate(cast, actor, null, 0));
        SkillCastEngine.Enter(cast, actor, null, 0);
        double end = 4 * SkillCastEngine.Step;
        CastAdvanceResult Tick() => SkillCastEngine.Advance(cast, actor, null, 4, end, _ => 0, _ => true,
            _ => { trace.Add("event"); return true; }, slot => trace.Add($"jump:{slot}"));
        Check.Equal(CastAdvanceResult.Running, Tick());
        Check.Equal(0, cast.CurrentSlot);
        Check.Equal(IncomingCastResult.Buffered, SkillCastEngine.TryHandleIncoming(cast, Method(), Request(), null, end));
        Check.Equal(CastAdvanceResult.Running, Tick());
        Check.Equal(4, cast.CurrentSlot);
        Check.Equal(new SkillHitResult(22, 3), SkillCastEngine.Hit(cast, actor, null, 4, new(11, 3)));
        Check.True(trace.SequenceEqual(new[] { "validate", "validate", "enter:0", "paid", "event", "release", "jump:4", "enter:4" }));
    }

    [Test]
    static void launched_unit_pins_original_module_until_settlement()
    {
        using var module = new Module();
        int releases = 0;
        using var state = new ActiveCastState(Graph(Method()), 0, 0,
            lease: new ModuleLease(module, module.Manifest, () => releases++));
        using var unit = new ActiveMethodUnit(new Actor().Ref, null, 1, 20018, default, null, 2, null, state.Skill.Key, 0)
            { ReleasePin = state.PinUnit() };
        state.Dispose();
        Check.Equal(0, releases);
        Check.True(!unit.Settle(1, _ => throw new Exception()));
        Check.True(unit.Settle(2, _ => Check.Equal(0, releases)));
        Check.Equal(1, releases);
        Check.True(!unit.Settle(3, _ => throw new Exception()));
    }

    [Test]
    static void movement_preserves_mobile_cast_and_otherwise_broadcasts_stop_and_releases_lease()
    {
        using var saves = new OfflineControlPlane();
        using var module = new Module();
        var combat = new OnlineCombat(null, saves, () => 0, _ => 0);
        var player = new OnlinePlayer { InWorld = true, AutoId = 1, SceneId = 1 };
        var observer = new OnlinePlayer { InWorld = true, AutoId = 2, SceneId = 1 };
        var outsider = new OnlinePlayer { InWorld = true, AutoId = 3, SceneId = 2 };
        OnlinePlayer[] peers = [player, observer, outsider];
        int releases = 0;
        ActiveCastState Attach(bool mobile)
        {
            var state = new ActiveCastState(Graph(Method(flags: SkillCastEngine.ClearLastSkill)), 0, 0,
                lease: new ModuleLease(module, module.Manifest, () => releases++)) { AllowsMovement = mobile };
            SkillCastEngine.TryHandleIncoming(state, Method(), Request(), null, 0);
            player.OnlineCast = new(null, player.SceneId, Skill, 60, null, 0, new(null, state), state);
            return state;
        }

        var mobile = Attach(true);
        Check.Equal(0, combat.InterruptPlayerCast(player, peers, 60, moving: true).Count);
        Check.True(mobile.Buffered != null && mobile.Lease != null);
        combat.InterruptPlayerCast(player, peers, 60);
        var stationary = Attach(false);
        var packets = combat.InterruptPlayerCast(player, peers, 60, moving: true);
        Check.Equal(2, packets.Count);
        Check.True(packets.Select(packet => packet.Target).SequenceEqual(peers.Take(2)));
        Check.True(packets.All(packet => packet.Message is SkillStop));
        Check.True(player.OnlineCast == null && stationary.Buffered == null && stationary.Lease == null);
        Check.Equal(2, releases);
    }
}
