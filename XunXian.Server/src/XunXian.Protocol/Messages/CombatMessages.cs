namespace XunXian.Protocol;

public sealed record SkillStart(ushort Actor, ushort Skill, ushort Target, byte Method, uint Seed, ushort Yaw,
    float X, float Z, ulong Navigation) : ServerMessage;
public sealed record SkillStop(ushort Actor, ushort Yaw, uint Seed = 0) : ServerMessage;
public sealed record SkillRejected(SkillRejection Reason) : ServerMessage;
public enum SkillRejection { Busy, OutOfRange, Denied, TargetUnavailable }
public sealed record SkillCooldown(bool Active, ushort Group, uint Duration = 1, uint Remaining = 1) : ServerMessage;
public sealed record CombatValue(ushort TargetAutoId, uint Amount, byte Kind) : ServerMessage;
public sealed record CharacterDeath(ushort TargetAutoId) : ServerMessage;
public sealed record FightStatus(ushort ObjectAutoId, bool Active) : ServerMessage;
public sealed record SwordState(ushort ObjectAutoId, ushort Group, ushort Serial, bool Remove, int Duration = -1, int Tip = 0) : ServerMessage;
public sealed record TargetSelection(ushort ActorAutoId, ushort TargetAutoId = 0) : ServerMessage;
