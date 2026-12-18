using Server;
using XunXian.Core;
using XunXian.Gameplay.Skills;
using XunXian.Protocol;
using XunXian.Scripting.Modules;

namespace XunXian.Runtime.Scenes;

public sealed record BufferedCast(WorldSkillTaskCommand Request, ActorRef? Target, double QueuedAt);

public sealed class ActiveCastState(CompiledSkill skill, double start, uint seed, ActorRef? target = null,
    CastAim? aim = null, ISkillBehavior? behavior = null, ModuleLease? lease = null) : IDisposable
{
    public CompiledSkill Skill { get; } = skill;
    public int CurrentSlot { get; internal set; } = skill.EntrySlot;
    public double MethodStartTime { get; internal set; } = start;
    public bool Paid { get; internal set; }
    public int NextEventCursor { get; internal set; }
    public uint Seed { get; internal set; } = seed;
    public ActorRef? Target { get; } = target;
    public CastAim? Aim { get; } = aim;
    public ISkillBehavior? Behavior { get; } = behavior;
    public ModuleLease? Lease { get; private set; } = lease;
    public BufferedCast? Buffered { get; internal set; }
    public bool AllowsMovement { get; init; }
    public CompiledMethod Method => Skill.Methods.First(method => method.Slot == CurrentSlot);
    internal SkillJump? Continuation { get; set; }
    internal SkillCastEngine.TimedEntry[]? Timeline { get; set; }
    internal bool Ended { get; set; }
    private int units;
    private bool disposed;

    internal Action PinUnit()
    {
        units++;
        return () => { units--; ReleaseIfUnused(); };
    }

    public void Dispose()
    {
        disposed = Ended = true;
        Buffered = null;
        ReleaseIfUnused();
    }

    private void ReleaseIfUnused()
    {
        if (!disposed || units != 0) return;
        Lease?.Dispose();
        Lease = null;
    }
}

public enum IncomingCastResult { RejectBusy, InterruptNow, Buffered }
public enum CastAdvanceResult { Running, Finished, Interrupted }

public static class SkillCastEngine
{
    public const uint CanBreakOther = 0x8000u;
    public const uint BreakableByOther = 0x10000u;
    public const uint ClearLastSkill = 0x2u;
    internal const double Step = WorldClock.StepMs / 1000.0;
    internal readonly record struct TimedEntry(long Frame, int Order, CompiledSkillEvent? Event, SkillJump? Jump);

    internal static byte WireMethod(int slot) => (byte)(0x80 | slot);

    public static IncomingCastResult TryHandleIncoming(ActiveCastState current, CompiledMethod incomingEntry,
        WorldSkillTaskCommand request, ActorRef? target, double now)
    {
        uint flags = current.Method.Flags;
        bool canBreak = (incomingEntry.Flags & CanBreakOther) != 0;
        bool breakable = (flags & BreakableByOther) != 0;
        bool same = request.SkillId == current.Skill.Key.SkillId;
        if (!same && (canBreak || breakable)) return IncomingCastResult.InterruptNow;
        if (!(same && current.Continuation != null) && ((flags & ClearLastSkill) == 0 || canBreak || breakable))
            return IncomingCastResult.RejectBusy;
        current.Buffered = new(request, target, now);
        return IncomingCastResult.Buffered;
    }

    public static string? Validate(ActiveCastState state, CombatActor source, CombatActor? target, long frame) =>
        state.Behavior?.OnValidate(Context(state, source, target, frame));

    public static void Enter(ActiveCastState state, CombatActor source, CombatActor? target, long frame) =>
        state.Behavior?.OnMethodEnter(Context(state, source, target, frame));

    public static SkillHitResult Hit(ActiveCastState state, CombatActor source, CombatActor? target, long frame,
        SkillHitResult proposed, int? releaseSlot = null) => state.Behavior?.OnHit(
            Context(state, source, target, frame) with { MethodSlot = releaseSlot ?? state.CurrentSlot }, proposed) ?? proposed;

    private static SkillHookContext Context(ActiveCastState state, CombatActor source, CombatActor? target, long frame) =>
        new(state.Skill, state.CurrentSlot, source, target, state.Aim, frame);

    private static long FrameAt(CompiledMethod method, SkillEventTime time) =>
        (time.Anchor == SkillEventAnchor.MethodEnd ? (long)method.Frames : 0) + time.Frames;

    public static CastAdvanceResult Advance(ActiveCastState state, CombatActor source, CombatActor? target,
        long worldFrame, double now, Func<int, int> draw, Func<IReadOnlyList<SkillCost>, bool> onPay,
        Func<CompiledSkillEvent, bool> onEvent, Action<int> onMethodJump)
    {
        if (state.Ended || !source.IsAlive || (state.Target is { } expected &&
            (target?.Ref != expected || target is { IsAlive: false, IsDown: false })))
            return End(CastAdvanceResult.Interrupted);
        var method = state.Method;
        var timeline = state.Timeline ??= method.Events.Select(item => new TimedEntry(FrameAt(method, item.Time), item.Order, item, null))
            .Concat(method.Jumps.Select(jump => new TimedEntry(FrameAt(method, jump.Time), jump.Order, null, jump)))
            .Append(new(FrameAt(method, method.PaymentTime ?? new(SkillEventAnchor.MethodEnd, 0)), int.MinValue, null, null))
            .OrderBy(item => item.Frame).ThenBy(item => item.Order).ToArray();
        var context = Context(state, source, target, worldFrame);
        state.Behavior?.OnTick(context);
        while (state.NextEventCursor < timeline.Length)
        {
            var entry = timeline[state.NextEventCursor];
            if (now < state.MethodStartTime + entry.Frame * Step) return CastAdvanceResult.Running;
            state.NextEventCursor++;
            if (entry.Event is { } effect)
            {
                if (!onEvent(effect)) return End(CastAdvanceResult.Interrupted);
                state.Behavior?.OnRelease(context);
            }
            else if (entry.Jump is { } jump)
            {
                if (jump.Mode == 7) state.Continuation ??= jump;
                else if (jump.Mode switch
                {
                    0 => true,
                    1 => source.HasState(jump.Operand),
                    5 => target?.IsDown == true,
                    8 => draw(100) < jump.Operand,
                    _ => false
                }) return MoveTo(jump.DestinationSlot);
            }
            else if (!state.Paid)
            {
                if (!onPay(method.Costs)) return End(CastAdvanceResult.Interrupted);
                state.Paid = true;
                state.Behavior?.OnPaid(context);
            }
        }
        if (now < state.MethodStartTime + method.Frames * Step) return CastAdvanceResult.Running;
        if (state.Continuation is { } continuation)
        {
            if (state.Buffered is not { } next) return CastAdvanceResult.Running;
            if (next.Request.SkillId == state.Skill.Key.SkillId && next.Target == state.Target)
            {
                state.Buffered = null;
                return MoveTo(continuation.DestinationSlot);
            }
        }
        if (state.Buffered != null) return End(CastAdvanceResult.Finished);
        return method.FallthroughSlot is int slot ? MoveTo(slot) : End(CastAdvanceResult.Finished);

        CastAdvanceResult End(CastAdvanceResult result)
        {
            state.Ended = true;
            return result;
        }

        CastAdvanceResult MoveTo(int slot)
        {
            if (!state.Skill.Methods.Any(candidate => candidate.Slot == slot)) return End(CastAdvanceResult.Interrupted);
            state.CurrentSlot = slot;
            state.MethodStartTime = now;
            state.Paid = false;
            state.NextEventCursor = 0;
            state.Timeline = null;
            state.Continuation = null;
            onMethodJump(slot);
            Enter(state, source, target, worldFrame);
            return CastAdvanceResult.Running;
        }
    }
}

public sealed class ActiveMethodUnit(ActorRef source, ActorRef? target, int unitId, int eventCode, Vec3F origin,
    CastAim? aim, double due, CompiledContact? contact, SkillKey skill, uint seed, ModuleLease? lease = null) : IDisposable
{
    public ActorRef Source { get; } = source;
    public ActorRef? Target { get; } = target;
    public int UnitId { get; } = unitId;
    public int EventCode { get; } = eventCode;
    public Vec3F Origin { get; } = origin;
    public CastAim? Aim { get; } = aim;
    public double Due { get; } = due;
    public CompiledContact? Contact { get; } = contact;
    public SkillKey Skill { get; } = skill;
    public uint Seed { get; } = seed;
    public ModuleLease? Lease { get; private set; } = lease;
    internal Action? ReleasePin { get; init; }
    private bool disposed;

    public bool Settle(double now, Action<ActiveMethodUnit> apply)
    {
        if (disposed || now < Due) return false;
        try { apply(this); }
        finally { Dispose(); }
        return true;
    }

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        Lease?.Dispose();
        Lease = null;
        ReleasePin?.Invoke();
    }
}
