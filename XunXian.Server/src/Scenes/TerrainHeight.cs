using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

public sealed class TerrainHeight
{
    private readonly byte[]?[,] tiles = new byte[16,16][];
    private TerrainHeight() { }

    public static TerrainHeight Decode(byte[] data)
    {
        if (data.Length < 4 || ReadUInt32LittleEndian(data) != 100) throw new InvalidDataException("unknown terrain version");
        var terrain = new TerrainHeight();
        var rest = data.AsSpan(4);
        for (int x = 0; x < 16; x++)
        for (int z = 0; z < 16; z++)
        {
            if (rest.Length < 12) throw new InvalidDataException("truncated tile header");
            int count = ReadInt32LittleEndian(rest[8..]);
            if (ReadInt32LittleEndian(rest) != x || ReadInt32LittleEndian(rest[4..]) != z || count is not (0 or 65536))
                throw new InvalidDataException("unexpected tile header");
            rest = rest[12..];
            if (count == 0) continue;
            if (rest.Length < count * 4) throw new InvalidDataException("truncated tile data");
            terrain.tiles[x,z] = rest[..(count * 4)].ToArray();
            rest = rest[(count * 4)..];
        }
        if (!rest.IsEmpty) throw new InvalidDataException("unexpected terrain trailing bytes");
        return terrain;
    }

    public float Sample(int x, int z)
    {
        if ((uint)x >= 4096 || (uint)z >= 4096) throw new ArgumentOutOfRangeException();
        var tile = tiles[x/256,z/256] ?? throw new KeyNotFoundException("terrain tile missing");
        float value = ReadSingleLittleEndian(tile.AsSpan(4*((x%256)*256+z%256)));
        return float.IsFinite(value) ? value : throw new InvalidDataException("nonfinite terrain height");
    }

    public double? Height(double x,double z)
    {
        if (!(x >= 0 && x < 4095 && z >= 0 && z < 4095)) throw new ArgumentOutOfRangeException();
        int i = (int)x, j = (int)z;
        double dx = x-i, dz = z-j;
        return (1-dx)*(1-dz)*Sample(i,j) + dx*(1-dz)*Sample(i+1,j)
            + (1-dx)*dz*Sample(i,j+1) + dx*dz*Sample(i+1,j+1);
    }
}
