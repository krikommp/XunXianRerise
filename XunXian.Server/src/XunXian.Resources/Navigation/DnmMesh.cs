using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

public sealed class DnmMesh
{
    public readonly record struct Vertex(float X, float Y, float Z);
    public readonly record struct Face(int A, int B, int C)
    {
        internal bool Contains(int index) => A == index || B == index || C == index;
    }
    public readonly record struct LogicRecord(int Offset, uint FaceIndex, byte[] First, byte[] Second);
    public readonly record struct DoorRecord(byte[] Label, uint First, uint Second);

    public IReadOnlyList<Vertex> Vertices { get; private init; } = [];
    public IReadOnlyList<Face> Faces { get; private init; } = [];
    public IReadOnlyList<int> Links { get; private init; } = [];
    // Preserve serialized slot order; -1 is the 0xffffffff boundary marker.
    public IReadOnlyList<(int A, int B, int C)> Neighbors { get; private init; } = [];
    public IReadOnlyList<float> Bounds { get; private init; } = [];
    public IReadOnlyList<LogicRecord> Logic { get; private init; } = [];
    public IReadOnlyList<DoorRecord> Doors { get; private init; } = [];
    public IReadOnlyList<(int From, int To)> NonreciprocalEdges { get; private init; } = [];

    private DnmMesh() { }

    public static DnmMesh Decode(byte[] data)
    {
        if (data.Length < 43 || !data.AsSpan(0, 3).SequenceEqual("dnm"u8))
            throw new InvalidDataException("invalid DNM header");
        int offset = 3;
        ReadOnlySpan<byte> Take(int size)
        {
            if (size > data.Length - offset) throw new InvalidDataException("truncated DNM record");
            int start = offset;
            offset += size;
            return data.AsSpan(start, size);
        }
        int Index() => ReadInt32LittleEndian(Take(4));
        uint UInt() => ReadUInt32LittleEndian(Take(4));
        float Coordinate()
        {
            float value = ReadSingleLittleEndian(Take(4));
            return float.IsFinite(value) ? value : throw new InvalidDataException("nonfinite DNM coordinate");
        }
        byte[] Label()
        {
            uint size = UInt();
            if (size > 1023) throw new InvalidDataException("DNM label too long");
            return Take((int)size).ToArray();
        }

        if (ReadUInt16LittleEndian(Take(2)) != 1 || ReadUInt16LittleEndian(Take(2)) != 1)
            throw new InvalidDataException("unsupported DNM version/flags");
        uint nv = UInt(), nf = UInt(), nl = UInt(), nlogic = UInt(), ndoor = UInt();
        // Include both face tables and the minimum sizes of variable-length records before allocating.
        if (43L + 12L * nv + 24L * nf + 2L * nl + 12L * nlogic + 12L * ndoor > data.Length)
            throw new InvalidDataException("truncated DNM tables");

        var links = new int[nl];
        for (int i = 0; i < links.Length; i++) links[i] = ReadUInt16LittleEndian(Take(2));
        var vertices = new Vertex[nv];
        for (int i = 0; i < vertices.Length; i++) vertices[i] = new(Coordinate(), Coordinate(), Coordinate());
        var faces = new Face[nf];
        for (int i = 0; i < faces.Length; i++)
        {
            int a = Index(), b = Index(), c = Index();
            if ((uint)a >= nv || (uint)b >= nv || (uint)c >= nv || a == b || b == c || a == c)
                throw new InvalidDataException("invalid DNM face vertex indices");
            faces[i] = new(a, b, c);
        }
        var neighbors = new (int A, int B, int C)[nf];
        for (int i = 0; i < neighbors.Length; i++) neighbors[i] = (Index(), Index(), Index());
        float[] bounds = [Coordinate(), Coordinate(), Coordinate(), Coordinate()];

        var nonreciprocal = new List<(int, int)>();
        void ValidateNeighbor(int from, int to)
        {
            if (to == -1) return;
            if ((uint)to >= nf) throw new InvalidDataException("invalid DNM neighbor");
            var face = faces[from];
            var (a, b, c) = faces[to];
            int shared = (face.Contains(a) ? 1 : 0) + (face.Contains(b) ? 1 : 0) + (face.Contains(c) ? 1 : 0);
            if (shared != 2) throw new InvalidDataException("invalid DNM shared edge");
            var reverse = neighbors[to];
            if (reverse.A != from && reverse.B != from && reverse.C != from) nonreciprocal.Add((from, to));
        }
        for (int i = 0; i < neighbors.Length; i++)
        {
            ValidateNeighbor(i, neighbors[i].A);
            ValidateNeighbor(i, neighbors[i].B);
            ValidateNeighbor(i, neighbors[i].C);
        }

        var logic = new LogicRecord[nlogic];
        for (int i = 0; i < logic.Length; i++) logic[i] = new(offset, UInt(), Label(), Label());
        var doors = new DoorRecord[ndoor];
        for (int i = 0; i < doors.Length; i++) doors[i] = new(Label(), UInt(), UInt());
        if (offset != data.Length) throw new InvalidDataException("unexpected DNM trailing bytes");
        return new DnmMesh
        {
            Vertices = vertices, Faces = faces, Links = links, Neighbors = neighbors, Bounds = bounds,
            Logic = logic, Doors = doors, NonreciprocalEdges = nonreciprocal
        };
    }
}
