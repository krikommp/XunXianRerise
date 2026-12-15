using System.Security.Cryptography;
using System.Text;

namespace Server;

// Only durable commands are written. A chain also detects dropped/reordered interior records.
sealed class Journal : IDisposable
{
    private readonly FileStream file;
    private static readonly byte[] Header = "XXNET01\n"u8.ToArray();
    private const int MaxRecord = 4096;
    private byte[] previous = new byte[32];
    public bool Faulted { get; private set; }

    public Journal(string path, Action<string> replay)
    {
        file = new(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        try
        {
            if (file.Length == 0)
            {
                file.Write(Header);
                file.Flush(true);
                return;
            }
            Span<byte> header = stackalloc byte[Header.Length];
            file.ReadExactly(header);
            if (!header.SequenceEqual(Header)) throw new IOException("Unknown journal format");
            long boundary = file.Position;
            var buffer = new byte[MaxRecord];
            int count = 0;
            for (int b; (b = file.ReadByte()) >= 0;)
            {
                if (b != '\n')
                {
                    if (count == buffer.Length) throw new IOException("Oversized journal record");
                    buffer[count++] = (byte)b;
                    continue;
                }
                if (count < 66 || buffer[64] != ' ') throw new IOException("Malformed journal record");
                var body = buffer.AsSpan(65, count - 65);
                previous = Hash(body);
                if (Convert.ToHexString(previous) != Encoding.ASCII.GetString(buffer, 0, 64))
                    throw new IOException($"Bad journal checksum at {boundary}");
                replay(Encoding.UTF8.GetString(body));
                boundary = file.Position;
                count = 0;
            }
            if (count != 0)
            {
                file.SetLength(boundary);
                file.Position = boundary;
                file.Flush(true);
            }
        }
        catch (Exception ex)
        {
            file.Dispose();
            throw new IOException("Cannot recover journal", ex);
        }
    }

    private byte[] Hash(ReadOnlySpan<byte> body)
    {
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        hash.AppendData(previous);
        hash.AppendData(body);
        return hash.GetHashAndReset();
    }

    public void Append(string command)
    {
        var bytes = Encoding.UTF8.GetBytes(command);
        if (bytes.Length > MaxRecord-65) throw new InvalidDataException("Oversized journal record");
        Faulted = true;
        previous = Hash(bytes);
        file.Write(Encoding.ASCII.GetBytes(Convert.ToHexString(previous) + " "));
        file.Write(bytes);
        file.WriteByte(10);
        file.Flush(true);
        Faulted = false;
    }

    public void Dispose() => file.Dispose();
}
