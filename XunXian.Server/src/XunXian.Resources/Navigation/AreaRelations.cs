using System.Buffers.Binary;

namespace XunXian.Resources.Navigation;

public sealed class AreaRelations
{
    public IReadOnlySet<(ulong From, ulong To)> Edges { get; }

    private AreaRelations(HashSet<(ulong From, ulong To)> edges)
    {
        Edges = edges;
    }

    public static AreaRelations Decode(byte[] data)
    {
        ArgumentNullException.ThrowIfNull(data);
        if (data.Length < 3 || !data.AsSpan().StartsWith("dar"u8) || (data.Length - 3) % 16 != 0)
        {
            throw new InvalidDataException("invalid DAR format");
        }

        int count = (data.Length - 3) / 16;
        var edges = new HashSet<(ulong From, ulong To)>(count);
        var span = data.AsSpan(3);
        for (int i = 0; i < count; i++)
        {
            ulong a = BinaryPrimitives.ReadUInt64LittleEndian(span.Slice(i * 16, 8));
            ulong b = BinaryPrimitives.ReadUInt64LittleEndian(span.Slice(i * 16 + 8, 8));
            if (!edges.Add((a, b)))
            {
                throw new InvalidDataException("duplicate DAR edge");
            }
        }

        foreach (var (a, b) in edges)
        {
            if (a == b || !edges.Contains((b, a)))
            {
                throw new InvalidDataException("DAR edges are not reciprocal");
            }
        }

        return new AreaRelations(edges);
    }
}
