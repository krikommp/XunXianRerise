namespace XunXian.Protocol;

public sealed record SkillStart(ushort Actor, ushort Skill, ushort Target, byte Method, uint Seed, ushort Yaw,
    float X, float Z, ulong Navigation) : ServerMessage;
public sealed record TargetSkillStart(ushort Actor, ushort Skill, ushort Target, byte Method, uint Seed, ushort Yaw) : ServerMessage;
public sealed record SkillStop(ushort Actor, ushort Yaw, uint Seed = 0) : ServerMessage;
public sealed record ActorPosture(ushort Actor, byte Status, int First = 0, int Second = 0) : ServerMessage;
public static class ActorPostureStatus
{
    public const byte Normal = 0;
    public const byte Knockdown = 1;
    public const byte StandUp = 2;
    public const byte Knockback = 3;
    public const byte KnockbackDown = 4;
    public const byte Knockup = 5;
    public const byte Guard = 6;
}
public sealed record SkillRejected(SkillRejection Reason) : ServerMessage;
public enum SkillRejection
{
    Busy,
    OutOfRange,
    Denied,
    TargetUnavailable,
    ActionCancelled,
    StateForbidden,
    RideRoleForbidden,
    RideRequired,
    RideSkillUnavailable,
    PhysicalForbidden,
    SpellForbidden,
}
public sealed record SkillCooldown(bool Active, ushort Group, uint Duration = 1, uint Remaining = 1) : ServerMessage;
public sealed record CombatValue(ushort TargetAutoId, uint Amount, byte Kind) : ServerMessage;
public static class CombatValueKind
{
    public const byte IncomingDamage = 3;
    public const byte IncomingCriticalDamage = 4;
    public const byte Damage = 5;
    public const byte CriticalDamage = 6;
    public const byte ManaLoss = 7;
    public const byte IncomingShieldAbsorb = 15;
    public const byte TargetShieldAbsorb = 17;
    public const byte LuckyDamage = 19;
    public const byte IncomingHeal = 50;
    public const byte IncomingCriticalHeal = 51;
    public const byte PlayerResistSeconds = 52;
    public const byte TargetResistSeconds = 53;
    public const byte Heal = 57;
    public const byte CriticalHeal = 58;
}
public sealed record CharacterDeath(ushort TargetAutoId) : ServerMessage;
public sealed record FightStatus(ushort ObjectAutoId, bool Active) : ServerMessage;
public sealed record SwordState(ushort ObjectAutoId, ushort Group, ushort Serial, bool Remove, int Duration = -1, int Tip = 0) : ServerMessage;
public sealed record TargetSelection(ushort ActorAutoId, ushort TargetAutoId = 0) : ServerMessage;
