using System.Buffers.Binary;

namespace Server;

public static class RectangleTree
{
    public static NpcFreeRectangle Decode(byte[] data)
    {
        ArgumentNullException.ThrowIfNull(data);
        if (data.Length < 19 || (data.Length - 3) % 16 != 0 || !data.AsSpan().StartsWith("drt"u8))
            throw new InvalidDataException("Invalid DRT records");

        var ids = new HashSet<ulong>();
        var path = new Stack<(NpcFreeRectangle Node, List<NpcFreeRectangle> Children)>();
        NpcFreeRectangle? root = null;
        for (int offset = 3; offset < data.Length; offset += 16)
        {
            var record = data.AsSpan(offset, 16);
            ulong id = BinaryPrimitives.ReadUInt64LittleEndian(record);
            int x = BinaryPrimitives.ReadUInt16LittleEndian(record[8..]);
            int z = BinaryPrimitives.ReadUInt16LittleEndian(record[10..]);
            int width = BinaryPrimitives.ReadUInt16LittleEndian(record[12..]);
            int state = record[14]; // Byte 15 is unused, even when nonzero.
            if ((id & (1UL << 63)) == 0 || width == 0 || (width & (width - 1)) != 0 ||
                x + width > 4096 || z + width > 4096 || state is < 1 or > 3)
                throw new InvalidDataException("Invalid DRT node");
            if (!ids.Add(id)) throw new InvalidDataException("Duplicate DRT area identity");

            List<NpcFreeRectangle>? children = state == 3 ? new(4) : null;
            var node = new NpcFreeRectangle(id, x, z, width, state, children is null ? Array.Empty<NpcFreeRectangle>() : children);
            if (root is null)
            {
                if (x != 0 || z != 0 || width != 4096) throw new InvalidDataException("Invalid DRT root");
                root = node;
            }
            else
            {
                // Preorder records can return to any open ancestor. Shared edges are inclusive.
                while (path.TryPeek(out var top) && !Encloses(top.Node, node)) path.Pop();
                if (path.Count == 0) throw new InvalidDataException("DRT node outside root");
                var (parent, siblings) = path.Peek();
                if (width * 2 != parent.Width || siblings.Count >= 4)
                    throw new InvalidDataException("Invalid DRT parent");
                if ((x != parent.X && x != parent.X + width) || (z != parent.Z && z != parent.Z + width))
                    throw new InvalidDataException("Unaligned DRT quadrant");
                foreach (var sibling in siblings)
                    if (sibling.X == x && sibling.Z == z) throw new InvalidDataException("Duplicate DRT quadrant");
                siblings.Add(node);
            }
            if (children != null) path.Push((node, children));
        }
        return root!;
    }

    static bool Encloses(NpcFreeRectangle parent, NpcFreeRectangle node) =>
        parent.Width > node.Width && parent.X <= node.X && parent.Z <= node.Z &&
        node.X + node.Width <= parent.X + parent.Width && node.Z + node.Width <= parent.Z + parent.Width;
}
