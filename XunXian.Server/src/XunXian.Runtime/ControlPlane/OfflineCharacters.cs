using Server;
using XunXian.Persistence;

namespace XunXian.Runtime.ControlPlane;

public sealed class OfflineCharacters(OfflineControlPlane plane)
{
    private readonly CharacterDirectory directory = new(plane);

    public static ulong AccountId(string account) => CharacterDirectory.AccountId(account);

    public byte[]? Read(ulong account, ulong character)
    {
        return directory.Read(account, character);
    }

    internal static bool IsOwnedSave(byte[] blob, ulong account, ulong character)
    {
        var doc = SaveDocument.Parse(blob);
        return account != 0 && character != 0 && doc.Scalar(4) is ulong id && id == character &&
            doc.Scalar(5) is ulong owner && owner == account;
    }

    public ulong Resolve(ulong account) => directory.Resolve(account);

    public ulong[] Owned(ulong account) => directory.Owned(account);

    public ulong? Allocate(ulong account) => directory.Allocate(account);
}
