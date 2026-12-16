using XunXian.Protocol;

namespace XunXian.Gateway.Session;

public enum WorldLoadMode : byte
{
    SavedSnapshot = 0,
    ClientSnapshot = 1
}

public readonly record struct CharacterSaveSnapshot(byte[] data)
{
    internal byte[] Data { get; } = data;
}

public sealed record WorldLoad(CharacterSaveSnapshot Snapshot, WorldLoadMode Mode, byte Flag = 0, int Value = 0) : ServerMessage;
