using System.Collections.Immutable;
using XunXian.Core;

namespace XunXian.Gameplay.Skills;

public readonly record struct SkillKey(int SkillId, int Rank);
public enum ActorKind : byte { Player, Npc }
public readonly record struct ActorRef(ActorKind Kind, int ObjectId, long Generation);
public readonly record struct CastAim(Vec3F Position, ulong Navigation);

public interface ICareerStateComponent { }

public interface ICareerState
{
    T? Get<T>() where T : class, ICareerStateComponent;
    T GetOrCreate<T>() where T : class, ICareerStateComponent, new();
}

public interface CombatActor
{
    ActorRef Ref { get; }
    int SceneId { get; }
    byte Line { get; }
    Vec3F Position { get; }
    int Career { get; }
    bool IsAlive { get; }
    bool IsDown { get; }
    int Health { get; }
    int Mana { get; }
    int Rage { get; }
    int Stamina { get; }
    bool HasState(int group);
    ICareerState CareerState { get; }
}

public enum SkillResource : byte { Health, Mana, Rage, Stamina }
public enum SkillEventAnchor : byte { MethodStart, MethodEnd }
public readonly record struct SkillCost(SkillResource Resource, int Amount);
public readonly record struct SkillEventTime(SkillEventAnchor Anchor, int Frames);
public readonly record struct SkillJump(SkillEventTime Time, int Order, int Mode, int Operand, int DestinationSlot);
public enum SkillDamageKind : byte { Physical, Spell }

public abstract record CompiledSkillEvent(SkillEventTime Time, int Order);

public sealed record CompiledContact(SkillEventTime Time, int Order, byte Mode, float ReachMetres, int ArcDegrees,
    SkillDamageKind DamageKind, uint Flat, ushort Percent, ushort? HitStateGroup = null, int HitStateChance = 0,
    FlightSpec? Flight = null) : CompiledSkillEvent(Time, Order);

public sealed record CompiledState(SkillEventTime Time, int Order, byte Mode, ushort Group, int DurationSeconds,
    int IntervalSeconds, int RagePerPulse) : CompiledSkillEvent(Time, Order);

public sealed record CompiledRage(SkillEventTime Time, int Order, int Amount) : CompiledSkillEvent(Time, Order);
public sealed record CompiledDispel(SkillEventTime Time, int Order, int Mode, int Value) : CompiledSkillEvent(Time, Order);
public sealed record CompiledSpawnUnit(SkillEventTime Time, int Order, int EventCode, int UnitId, FlightSpec? Flight = null)
    : CompiledSkillEvent(Time, Order);
public sealed record CompiledSummon(SkillEventTime Time, int Order, int SummonType, int TemplateId)
    : CompiledSkillEvent(Time, Order);

public readonly record struct CompiledMethodDiagnostic(int Slot, int MethodKey, int EventCode, string Reason);

public sealed record CompiledMethod(int Slot, int MethodKey, uint Flags, int Frames, int TargetMask, int TargetMode,
    float ReachMetres, int? FallthroughSlot, SkillEventTime? PaymentTime, ImmutableArray<SkillCost> Costs,
    ImmutableArray<CompiledSkillEvent> Events, ImmutableArray<SkillJump> Jumps);

public sealed record CompiledSkill(SkillKey Key, uint Flags, int EntrySlot, ushort CooldownGroup, int CooldownSeconds,
    int WeaponFlags, bool AutoApproach, ImmutableArray<CompiledMethod> Methods,
    ImmutableArray<CompiledMethodDiagnostic> Diagnostics);

public readonly record struct SkillHookContext(CompiledSkill Skill, int MethodSlot, CombatActor Source, CombatActor? Target,
    CastAim? Aim, long WorldFrame);
public readonly record struct SkillHitResult(int Damage, int Healing);

public interface ISkillBehavior
{
    string? OnValidate(SkillHookContext context) => null;
    void OnMethodEnter(SkillHookContext context) { }
    void OnPaid(SkillHookContext context) { }
    void OnRelease(SkillHookContext context) { }
    SkillHitResult OnHit(SkillHookContext context, SkillHitResult proposed) => proposed;
    void OnTick(SkillHookContext context) { }
}
