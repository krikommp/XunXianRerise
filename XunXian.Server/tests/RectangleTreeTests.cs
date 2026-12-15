namespace Server;

static class RectangleTreeTests
{
    const ulong Root = 1UL << 63;

    static byte[] Drt(params (ulong Id, ushort X, ushort Z, ushort Width, byte State)[] records)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write("drt"u8);
        foreach (var record in records)
        {
            writer.Write(record.Id);
            writer.Write(record.X);
            writer.Write(record.Z);
            writer.Write(record.Width);
            writer.Write(record.State);
            writer.Write((byte)0);
        }
        return stream.ToArray();
    }

    [Test]
    static void ReadsSparsePreorderAndIgnoresTrailingByte()
    {
        var data = Drt((Root, 0, 0, 4096, 3), (Root + 1, 2048, 2048, 2048, 3),
            (Root + 2, 3072, 2048, 1024, 2), (Root + 3, 0, 0, 2048, 1));
        data[18] = 255;
        var root = RectangleTree.Decode(data);
        Check.Equal(Root, root.AreaId);
        Check.Equal(3, root.State);
        Check.Equal(4096L, root.Width);
        Check.Equal((byte)255, data[18]);
        Check.Equal(2, root.Children.Count);
        var leaf = root.Children[0].Children.Single();
        Check.Equal(Root + 2, leaf.AreaId);
        Check.Equal((3072L, 2048L, 1024L, 2), (leaf.X, leaf.Z, leaf.Width, leaf.State));
        Check.Equal(1, root.Children[1].State);
        Check.Equal(0, root.Children[1].Children.Count);
    }

    static void Reject(byte[] data)
    {
        try { RectangleTree.Decode(data); }
        catch (InvalidDataException) { return; }
        throw new Exception("Accepted invalid DRT data");
    }

    [Test]
    static void ValidatesHeaderAndNodeFields()
    {
        var data = Drt((Root, 0, 0, 4096, 2));
        Check.Equal(2, RectangleTree.Decode(data).State);
        Reject(Drt());
        Reject(data[..^1]);
        data[0] = 0;
        Reject(data);
        Reject(Drt((1, 0, 0, 4096, 1)));
        Reject(Drt((Root, 0, 0, 2048, 1)));
        Reject(Drt((Root, 0, 0, 4096, 4)));
        Reject(Drt((Root, 0, 0, 4096, 3), (Root + 1, 2049, 0, 2048, 1)));
    }

    [Test]
    static void RejectsInvalidPreorderAndDuplicateQuadrantsOrIds()
    {
        var root = (Id: Root, X: (ushort)0, Z: (ushort)0, Width: (ushort)4096, State: (byte)3);
        Reject(Drt(root, (Root, 0, 0, 2048, 1)));
        Reject(Drt(root, (Root + 1, 0, 0, 2048, 1), (Root + 2, 0, 0, 2048, 2)));
        Reject(Drt(root, (Root + 1, 0, 0, 2048, 1), (Root + 2, 0, 0, 1024, 2)));
        Reject(Drt(root, (Root + 1, 0, 0, 1024, 1)));
        Reject(Drt(root, (Root + 1, 1, 0, 2048, 1)));
    }
}
