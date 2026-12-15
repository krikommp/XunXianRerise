using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

static class DnmMeshTests
{
    internal static byte[] Mesh(int labelSize = 3, bool square = false, bool door = true, bool connected = true)
    {
        using var stream = new MemoryStream();
        using var w = new BinaryWriter(stream);
        w.Write("dnm"u8); w.Write((ushort)1); w.Write((ushort)1);
        w.Write(4); w.Write(2); w.Write(2); w.Write(1); w.Write(door ? 1 : 0);
        w.Write((ushort)65535); w.Write((ushort)7);
        if (square) { w.Write(0f); w.Write(0f); w.Write(0f); }
        else { w.Write(-1.5f); w.Write(2.25f); w.Write(3f); }
        w.Write(1f); w.Write(0f); w.Write(0f);
        w.Write(0f); w.Write(0f); w.Write(1f);
        w.Write(1f); w.Write(0f); w.Write(1f);
        w.Write(0); w.Write(square ? 2 : 1); w.Write(square ? 1 : 2);
        w.Write(2); w.Write(square ? 3 : 1); w.Write(square ? 1 : 3);
        w.Write(-1); w.Write(connected ? 1 : -1); w.Write(-1);
        w.Write(-1); w.Write(-1); w.Write(-1);
        w.Write(-2f); w.Write(0f); w.Write(1f); w.Write(3f);
        w.Write(99); w.Write(0); w.Write(2); w.Write((byte)255); w.Write((byte)0);
        if (door) { w.Write(labelSize); w.Write(new byte[labelSize]); w.Write(0); w.Write(1); }
        return stream.ToArray();
    }

    [Test] static void dnm_preserves_geometry_and_serialized_records()
    {
        var mesh = DnmMesh.Decode(Mesh(1023));
        Check.True(mesh.Links.SequenceEqual(new[] { 65535, 7 }));
        Check.Equal(4, mesh.Vertices.Count);
        Check.Equal(new DnmMesh.Vertex(-1.5f, 2.25f, 3f), mesh.Vertices[0]);
        Check.Equal(2, mesh.Faces.Count);
        Check.Equal(new DnmMesh.Face(2, 1, 3), mesh.Faces[1]);
        Check.Equal((-1, 1, -1), mesh.Neighbors[0]);
        Check.Equal((0, 1), mesh.NonreciprocalEdges.Single());
        Check.Equal(3f, mesh.Bounds[3]);
        var logic = mesh.Logic.Single();
        Check.Equal(143, logic.Offset);
        Check.Equal(99u, logic.FaceIndex);
        Check.Equal(0, logic.First.Length);
        Check.True(logic.Second.SequenceEqual(new byte[] { 255, 0 }));
        var door = mesh.Doors.Single();
        Check.Equal(1023, door.Label.Length);
        Check.Equal((0u, 1u), (door.First, door.Second));
    }

    static void Reject(byte[] data)
    {
        try { DnmMesh.Decode(data); }
        catch (InvalidDataException) { return; }
        throw new Exception("invalid DNM accepted");
    }

    [Test] static void dnm_rejects_bad_lengths_and_headers()
    {
        var data = Mesh();
        for (int length = 0; length < data.Length; length++) Reject(data[..length]);
        Reject([..data, 0]);
        Reject(Mesh(1024));
        foreach (int offset in new[] { 0, 3, 5, 7, 11, 15, 19, 23 })
        {
            var invalid = Mesh();
            WriteUInt32LittleEndian(invalid.AsSpan(offset), uint.MaxValue);
            Reject(invalid);
        }
    }

    [Test] static void dnm_validates_coordinates_faces_and_shared_edges()
    {
        const int vertices = 31, faces = 79, neighbors = 103, bounds = 127;
        foreach (int offset in new[] { vertices, bounds })
        {
            var invalid = Mesh();
            WriteSingleLittleEndian(invalid.AsSpan(offset), float.NaN);
            Reject(invalid);
        }
        foreach (var (offset, value) in new[] { (faces, 1), (faces, 4), (neighbors, 2), (neighbors, 0), (faces + 20, 0) })
        {
            var invalid = Mesh();
            WriteInt32LittleEndian(invalid.AsSpan(offset), value);
            Reject(invalid);
        }
        var reciprocal = Mesh();
        WriteInt32LittleEndian(reciprocal.AsSpan(neighbors + 12), 0);
        Check.Equal(0, DnmMesh.Decode(reciprocal).NonreciprocalEdges.Count);
    }
}
