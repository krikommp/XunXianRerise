namespace XunXian.Protocol;

public sealed record SelectTarget(ushort TargetId) : IClientRequest;
public sealed record ChangeMoveMethod(byte Method) : IClientRequest;
public sealed record OpenLoot(ushort TargetId) : IClientRequest;
public sealed record TakeAllLoot : IClientRequest;
// Mode 0: revive at portal; 1: accept a revival invitation; 4: decline it.
public sealed record ReviveAtPortal(ushort Mode = 0) : IClientRequest;
public sealed record CancelState(ushort Serial) : IClientRequest;
public sealed record ReturnToSelection(int Ping) : IClientRequest;
public sealed record MoveItem(ushort Source, ushort Destination) : IClientRequest
{
    public ushort Quantity { get; init; }
}
public sealed record ToggleAvatar(ushort FlagIndex) : IClientRequest
{
    public ushort Position { get; init; }
}
public sealed record UseItem(ushort Position) : IClientRequest
{
    public ushort Target { get; init; }
    public byte Argument { get; init; }
}
public sealed record AcceptQuest(ushort QuestId) : IClientRequest;
public sealed record CompleteQuest(ushort QuestId) : IClientRequest;

public sealed record WorldTaskCommand(byte Task, ushort WPara, float X, float Y, float Z, ulong AreaId, bool Predicted = false) : IClientRequest
{
    public bool StopsMovement => Task == 0;
    public bool StartsMovement => Task == 4;
}

public sealed record WorldSkillTaskCommand(
    ushort SkillId,
    ushort TargetId,
    (float X, float Y, float Z) Position,
    ulong AreaId,
    (float X, float Y, float Z) AimXyz,
    ulong AimNavigation,
    uint ClientTick) : IClientRequest
{
    // In the captured item skill task this word identifies the source inventory position.
    public ushort Argument { get; init; }
}

public sealed record PrivateChatMessage(string PeerName, string Text) : IClientRequest;
