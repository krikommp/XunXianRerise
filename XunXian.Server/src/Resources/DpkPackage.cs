using System;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

// Standalone server copy of the read-only codec in XunXian.Studio/Package.cs.
public static class DpkPackage
{
    private const int BlockSize = 1024;
    private const int RootCapacity = BlockSize - 32;
    private const int HeaderSize = 48;

    public static byte[] Read(string file, int block)
    {
        ArgumentOutOfRangeException.ThrowIfNegativeOrZero(block);
        using var stream = File.OpenRead(file);
        using var reader = new BinaryReader(stream);
        if (!reader.ReadBytes(12).AsSpan().SequenceEqual("whpackage1.0"u8))
            throw new InvalidDataException("Invalid DPK signature.");

        stream.Position = (long)block * BlockSize;
        uint previous = reader.ReadUInt32();
        uint next = reader.ReadUInt32();
        uint tail = reader.ReadUInt32();
        uint size = reader.ReadUInt32();
        if (size < HeaderSize || size > 128 * 1024 * 1024 || size > stream.Length)
            throw new InvalidDataException("Invalid DPK entry size.");

        // Some atlas95 entries have no tail pointer for a self-contained root.
        if (previous == 0 && next == 0 && tail == 0 && size <= RootCapacity)
            tail = (uint)block;

        byte[] entry = new byte[(int)size];
        stream.Position += 16;
        int count = Math.Min(entry.Length, RootCapacity);
        stream.ReadExactly(entry.AsSpan(0, count));
        uint current = (uint)block;
        while (count < entry.Length)
        {
            if (next == 0 || next == block)
                throw new InvalidDataException("Broken DPK block chain.");
            stream.Position = (long)next * BlockSize;
            if (reader.ReadUInt32() != current)
                throw new InvalidDataException("Invalid DPK block backlink.");
            current = next;
            next = reader.ReadUInt32();
            int take = Math.Min(entry.Length - count, BlockSize - 8);
            stream.ReadExactly(entry.AsSpan(count, take));
            count += take;
        }
        if (current != tail)
            throw new InvalidDataException("DPK tail mismatch.");
        return Decode(entry);
    }

    private static byte[] Decode(byte[] entry)
    {
        ReadOnlySpan<byte> header = entry.AsSpan(0, HeaderSize);
        int flags = header[15];
        uint plainSize = ReadUInt32LittleEndian(header[36..]);
        uint storedSize = ReadUInt32LittleEndian(header[40..]);
        if (!header.StartsWith("whsc1.0"u8) || ReadUInt32LittleEndian(header[32..]) != 0 ||
            storedSize > entry.Length - HeaderSize || plainSize > 128 * 1024 * 1024)
            throw new InvalidDataException("Invalid WHSC header.");

        Span<byte> payload = entry.AsSpan(HeaderSize, (int)storedSize);
        if ((flags & 2) != 0)
            Decrypt(payload, (flags & 4) != 0 ? "gandiaos"u8 : "tianxiaw"u8);

        byte[] result;
        if ((flags & 1) != 0)
        {
            using var input = new MemoryStream(entry, HeaderSize, payload.Length, writable: false);
            using var zlib = new ZLibStream(input, CompressionMode.Decompress);
            result = new byte[(int)plainSize];
            zlib.ReadExactly(result);
            if (zlib.ReadByte() != -1)
                throw new InvalidDataException("WHSC decompressed size mismatch.");
        }
        else
        {
            if (payload.Length != plainSize)
                throw new InvalidDataException("WHSC size mismatch.");
            result = payload.ToArray();
        }
        if (!header[16..32].SequenceEqual(MD5.HashData(result)))
            throw new InvalidDataException("WHSC MD5 mismatch.");
        return result;
    }

    private static void Decrypt(Span<byte> data, ReadOnlySpan<byte> key)
    {
        int full = data.Length / 8 * 8;
        Span<byte> residual = data[full..];
        // Decode the partial block while the preceding ciphertext is still intact.
        if (!residual.IsEmpty)
        {
            int parity = (residual[0] + residual[^1]) & 1;
            for (int left = 0; left < residual.Length / 2; left++)
            {
                int right = residual.Length - 1 - left;
                if (((residual[left] + residual[right]) & 1) == parity)
                    (residual[left], residual[right]) = (residual[right], residual[left]);
            }
            byte prior = 0;
            for (int i = 0; i < residual.Length; i++)
            {
                byte value = residual[i];
                int previous = full == 0 ? 0 : data[full - 8 + i];
                residual[i] = (byte)(value ^ key[i] ^ prior ^ previous);
                prior = value;
            }
        }
        if (full == 0) return;
        using var des = DES.Create();
        des.Key = key.ToArray();
        des.DecryptCbc(data[..full], new byte[8], data[..full], PaddingMode.None);
    }
}
