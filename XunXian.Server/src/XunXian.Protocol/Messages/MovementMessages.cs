using XunXian.Core;

namespace XunXian.Protocol;

public sealed record GroundMovement(ushort Actor, byte Mode, Vec3F Point, ulong Navigation, float Speed) : ServerMessage;
public sealed record MoveMethod(ushort Actor, byte Method) : ServerMessage;
public sealed record Facing(ushort Actor, ushort Yaw) : ServerMessage;
