namespace XunXian.Protocol;

public sealed record SceneInit(ushort SceneId, ushort SceneAutoId, ushort ObjectAutoId, float X, float Z, uint GameTime) : ServerMessage;
public sealed record PlayerCreate(ushort ObjectAutoId, ushort Model, byte Level, byte Career, (float X, float Y, float Z) Xyz,
    ulong NavId, ulong OnlyId, string Name, ushort[]? Equipment = null, byte MoveMethod = 1, ushort Yaw = 0) : ServerMessage;
public sealed record CharacterOutOfSight(ushort ObjectAutoId) : ServerMessage;
public sealed record CharacterCreateFollowup(ushort ObjectAutoId) : ServerMessage;
public sealed record NpcCreate(ushort ObjectAutoId, ushort TemplateId, byte Level, (float X, float Y, float Z) Xyz,
    ulong NavId, string Name, int HealthRatio = 100, int ManaRatio = 100, ushort Yaw = 0) : ServerMessage;
public sealed record RevivalMove(ushort ActorAutoId, float X, float Y, float Z, ulong NavId) : ServerMessage;
public sealed record RevivalClear(ushort ActorAutoId) : ServerMessage;
public sealed record SceneText(int TalkId, int Value = 0, byte MessageType = 9) : ServerMessage;
