using System.Buffers.Binary;
using System.Security.Cryptography;
using System.Text;
using Server;
using XunXian.Persistence;

namespace XunXian.Runtime.ControlPlane;

public sealed record CharacterCreation(ulong CharacterId, byte[] Save);

public sealed class CharacterDirectory(OfflineControlPlane plane)
{
    public NewCharacterSetup? Setup { get; set; }

    internal static byte[] EncodeLobbyPreview(byte[] save) => CharacterPreview.Encode(save);
    internal static byte[] EncodeWorldLoad(byte[] save) => CharacterPreview.EncodeWorldLoad(save);

    public static ulong AccountId(string account)
    {
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes(account));
        return 1 + BinaryPrimitives.ReadUInt64LittleEndian(hash) % (long.MaxValue - 100000UL);
    }

    public byte[]? Read(ulong account, ulong character)
    {
        if (account == 0 || character == 0 || plane.ReadSave(character.ToString()) is not {} blob) return null;
        return OfflineCharacters.IsOwnedSave(blob, account, character) ? blob : null;
    }

    public ulong Resolve(ulong account)
    {
        ulong allocated = checked(account + 100000);
        if (Read(account, allocated) != null) return allocated;
        return Owned(account).FirstOrDefault(allocated);
    }

    public ulong[] Owned(ulong account)
    {
        if (account == 0) return [];
        if (plane.OwnedCharacters(account) is { } ids) return ids;
        return plane.CharacterKeys().Order(StringComparer.Ordinal)
            .Select(key => ulong.TryParse(key, out var id) ? id : 0)
            .Where(id => id != 0 && Read(account, id) != null).ToArray();
    }

    public ulong? Allocate(ulong account)
    {
        if (Owned(account).Length >= 5) return null;
        ulong id = checked(account + 100000);
        if (id != 0 && plane.ReadSave(id.ToString()) == null) return id;
        for (int attempt = 0; attempt < int.MaxValue; attempt++)
        {
            ulong candidate = AccountId($"{account}/{attempt}");
            if (plane.ReadSave(candidate.ToString()) == null) return candidate;
        }
        throw new InvalidOperationException("character identifiers exhausted");
    }

    public CharacterCreation? Create(ulong account, string name, byte line, int model, int career)
    {
        if (Setup == null || Allocate(account) is not ulong character) return null;
        var blob = Setup.Create(character, account, name, line, model, career);
        plane.CreateCharacter(account, character, blob);
        return new(character, blob);
    }
}
