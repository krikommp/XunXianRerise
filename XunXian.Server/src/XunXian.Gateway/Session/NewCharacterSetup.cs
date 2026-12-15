using System.Buffers.Binary;
using System.Security.Cryptography;
using Server;
using XunXian.Gameplay.Inventory;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Resources.World;

namespace XunXian.Gateway.Session;

public sealed record NewCharacterSetup(ushort SceneId, Vec3F Position, TableSet Tables)
{
    public byte[] Create(ulong characterId, ulong accountId, string name, byte line, int model, int career)
    {
        var blob = GatewayLobby.FixturePlayerData(characterId, accountId, name, SceneId, line,
            (Position.X, Position.Y, Position.Z), (model, 0, career));
        return Initialize(blob, model, career);
    }

    public byte[] InitializeIncompleteSave(byte[] blob)
    {
        var document = SaveDocument.Parse(blob);
        if (document.Records().Any(record => record.Id is not (1 or 2 or 3 or 4 or 5 or 7 or 10 or 28 or 36)))
            return blob;

        var attrs = PlayerAttributes.Read(blob);
        if (attrs.Keys.Any(key => key is not (PlayerAttributeIds.Model or PlayerAttributeIds.Level or
                PlayerAttributeIds.Career or PlayerAttributeIds.LineFlag or PlayerAttributeIds.GzsIndex)) ||
            attrs.GetValueOrDefault(PlayerAttributeIds.Level) != 0 ||
            !attrs.TryGetValue(PlayerAttributeIds.Model, out int model) ||
            !attrs.TryGetValue(PlayerAttributeIds.Career, out int career))
            return blob;

        return Initialize(blob, model, career);
    }

    private byte[] Initialize(byte[] blob, int model, int career)
    {
        var plan = StarterInventory.BuildPlan(Tables, model, career);
        if (plan.Level is <= 0 or > byte.MaxValue)
            throw new InvalidDataException("invalid configured starter level");

        blob = SavedPlayerState.UpdateAttributes(blob, plan.InitialAttributes);
        blob = SavedSkills.GrantPlayerSkills(blob, plan.InitialSkills).Blob;
        blob = SavedSkills.SeedPlayerShortcuts(blob, plan.InitialShortcuts).Blob;
        blob = SavedPlayerState.UpdateBitFlags(blob, StarterInventory.AvatarToggles.Keys.ToDictionary(flag => flag, _ => true));

        var ids = new HashSet<ulong> { 0 };
        uint now = checked((uint)DateTimeOffset.UtcNow.ToUnixTimeSeconds());
        var units = new List<InventoryUnit>(plan.Grants.Length);
        Span<byte> random = stackalloc byte[sizeof(ulong)];
        foreach (var grant in plan.Grants)
        {
            ulong id;
            do
            {
                RandomNumberGenerator.Fill(random);
                id = BinaryPrimitives.ReadUInt64LittleEndian(random);
            } while (!ids.Add(id));

            units.Add(new InventoryUnit(StarterInventory.PackStarterItemUnit(
                checked((ushort)grant.TemplateId), id, checked((ushort)grant.FinalPosition),
                checked((ushort)grant.Wear), checked((ushort)grant.MaxWear), checked((ushort)grant.Quantity),
                grant.Bound ? (byte)8 : (byte)0, grant.Timed ? now : 0)));
        }
        return SavedInventory.Seed(blob, units, plan.BoxCapacities1To10);
    }
}
