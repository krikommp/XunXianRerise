using System.Buffers.Binary;
using System.Net;
using System.Security.Cryptography;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Server;

public sealed class LineTickets
{
    private sealed record Grant(IPAddress Address, uint Password, byte? Line, long Expires);
    private readonly Dictionary<uint, Grant> grants = [];
    private uint sequence = 65535;

    internal LineTicket Issue(IPAddress address, ushort worldPort, byte? line, long now)
    {
        lock (grants)
        {
            foreach (uint expired in grants.Where(g => g.Value.Expires <= now).Select(g => g.Key).ToArray())
                grants.Remove(expired);
            uint id = checked(++sequence);
            uint token = BinaryPrimitives.ReadUInt32LittleEndian(RandomNumberGenerator.GetBytes(sizeof(uint)));
            grants.Add(id, new(address, token, line, now + 30000));
            return new(id, IPAddress.Loopback, worldPort, token);
        }
    }

    internal bool TryUse(uint id, uint token, IPAddress address, long now, out byte? line)
    {
        line = null;
        lock (grants)
        {
            if (!grants.TryGetValue(id, out var found) || found.Expires <= now ||
                found.Password != token || !found.Address.Equals(address)) return false;
            grants.Remove(id);
            line = found.Line;
            return true;
        }
    }
}
