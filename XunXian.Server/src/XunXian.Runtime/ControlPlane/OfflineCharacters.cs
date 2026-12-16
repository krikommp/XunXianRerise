using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using Server;
using XunXian.Persistence;

namespace XunXian.Runtime.ControlPlane;

public sealed class OfflineCharacters(OfflineControlPlane plane)
{
    public static ulong AccountId(string account)
    {
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes(account));
        return 1 + BinaryPrimitives.ReadUInt64LittleEndian(hash) % (long.MaxValue - 100000UL);
    }

    public byte[]? Read(ulong account, ulong character)
    {
        if (account == 0 || character == 0 || plane.ReadSave(character.ToString()) is not {} blob) return null;
        return IsOwnedSave(blob, account, character) ? blob : null;
    }

    internal static bool IsOwnedSave(byte[] blob, ulong account, ulong character)
    {
        var doc = SaveDocument.Parse(blob);
        return account != 0 && character != 0 && doc.Scalar(4) is ulong id && id == character &&
            doc.Scalar(5) is ulong owner && owner == account;
    }

    public ulong Resolve(ulong account)
    {
        ulong allocated = checked(account + 100000);
        if (Read(account, allocated) != null) return allocated;
        foreach (var key in plane.CharacterKeys().Order(StringComparer.Ordinal))
            if (ulong.TryParse(key, out var id) && Read(account, id) != null) return id;
        return allocated;
    }
}
