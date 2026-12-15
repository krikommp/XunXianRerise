namespace XunXian.Gateway.Sight;

public readonly record struct SightPosition(float X, float Y, float Z);

public interface ISightSync
{
    IReadOnlyList<ulong> CollectVisibleActors(ulong observerId, SightPosition position, ushort radius);
}
