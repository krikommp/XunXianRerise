namespace XunXian.Protocol;

public sealed record PlayerAttribute(ushort Index, int Value) : ServerMessage;
public sealed record LegacyPlayerAttribute(int Index, int Value) : ServerMessage;
public sealed record ActorRatio(ushort Actor, byte AttributeFlag, ushort Percentage) : ServerMessage;
public sealed record PlayerBitFlag(ushort Index, bool Enabled) : ServerMessage;
