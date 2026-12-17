namespace XunXian.Protocol;

public sealed record QuestStatus(ushort QuestId, byte Status) : ServerMessage;
public sealed record QuestEntry(ushort QuestId, byte Timeout = 0) : ServerMessage;
