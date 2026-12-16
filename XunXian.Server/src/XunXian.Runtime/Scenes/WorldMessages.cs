using XunXian.Gameplay.Skills;

namespace XunXian.Protocol;

public sealed record MoveMethod(ushort Actor, byte Method) : ServerMessage;
public sealed record SkillRejected(SkillRejection Reason) : ServerMessage;
public enum SkillRejection { Busy, OutOfRange, Denied, TargetUnavailable }
public sealed record PlayerBitFlag(ushort Index, bool Enabled) : ServerMessage;
public sealed record EquipmentAppearanceChanged(ushort ObjectAutoId, byte Slot, ushort Model) : ServerMessage;
public sealed record FightStatus(ushort ObjectAutoId, bool Active) : ServerMessage;
public sealed record SwordState(ushort ObjectAutoId, ushort Group, ushort Serial, bool Remove, int Duration = -1, int Tip = 0) : ServerMessage;
public sealed record SkillStart(ushort Actor, ushort Skill, ushort Target, byte Method, uint Seed, ushort Yaw,
    float X, float Z, ulong Navigation) : ServerMessage;
public sealed record Facing(ushort Actor, ushort Yaw) : ServerMessage;
public sealed record SkillStop(ushort Actor, ushort Yaw, uint Seed = 0) : ServerMessage;
public sealed record SceneInit(ushort SceneId, ushort SceneAutoId, ushort ObjectAutoId, float X, float Z, uint GameTime) : ServerMessage;
public sealed record PlayerCreate(ushort ObjectAutoId, ushort Model, byte Level, byte Career, (float X, float Y, float Z) Xyz,
    ulong NavId, ulong OnlyId, string Name, ushort[]? Equipment = null, byte MoveMethod = 1, ushort Yaw = 0) : ServerMessage;
public sealed record CharacterOutOfSight(ushort ObjectAutoId) : ServerMessage;
public sealed record CharacterCreateFollowup(ushort ObjectAutoId) : ServerMessage;
public sealed record NpcCreate(ushort ObjectAutoId, ushort TemplateId, byte Level, (float X, float Y, float Z) Xyz,
    ulong NavId, string Name, int HealthRatio = 100, int ManaRatio = 100, ushort Yaw = 0) : ServerMessage;
public sealed record CombatValue(ushort TargetAutoId, uint Amount, byte Kind) : ServerMessage;
public sealed record CharacterDeath(ushort TargetAutoId) : ServerMessage;
public sealed record TargetSelection(ushort ActorAutoId, ushort TargetAutoId = 0) : ServerMessage;
public sealed record LootDialog(ushort CorpseAutoId) : ServerMessage;
public sealed record GroundMovement(ushort Actor, byte Mode, Vec3F Point, ulong Navigation, float Speed) : ServerMessage;
public sealed record RevivalMove(ushort ActorAutoId, float X, float Y, float Z, ulong NavId) : ServerMessage;
public sealed record RevivalClear(ushort ActorAutoId) : ServerMessage;
public sealed record QuestStatus(ushort QuestId, byte Status) : ServerMessage;
public sealed record QuestEntry(ushort QuestId, byte Timeout = 0) : ServerMessage;
public sealed record SceneText(int TalkId, int Value = 0, byte MessageType = 9) : ServerMessage;
public sealed record GmsEndGameReply(bool Ok) : ServerMessage;
