using XunXian.Core;
using System.Buffers.Binary;
using System.Security.Cryptography;
using Server;
using XunXian.Gameplay.Inventory;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Resources.World;
using XunXian.Resources.Tables;

namespace Server;

public sealed record NewCharacterSetup(ushort SceneId, Vec3F Position, TableSet Tables)
{
    public static NewCharacterSetup FromTables(ushort scene, Vec3F position, TableManager tables) =>
        new(scene, position, new TableSet(tables, new Dictionary<int, int>(),
            new Dictionary<string, string>(), new Dictionary<int, IReadOnlyList<string>>()));

    public byte[] Create(ulong characterId, ulong accountId, string name, byte line, int model, int career)
    {
        var blob = CreatePlayerData(characterId, accountId, name, SceneId, line,
            (Position.X, Position.Y, Position.Z), (model, 0, career));
        return Initialize(blob, model, career);
    }

    private static byte[] CreatePlayerData(
        ulong characterId,
        ulong accountId,
        string characterName,
        int sceneId,
        int gzsIndex,
        (float X, float Y, float Z) positionXyz,
        (int Model, int Level, int Career) appearance)
    {
        var blob = SaveWriter.EncodePlayerSave(
            onlyId: characterId,
            accountId: accountId,
            characterName: characterName,
            sceneId: (ushort)sceneId,
            gzsIndex: (byte)gzsIndex,
            positionXyz: new[] { positionXyz.X, positionXyz.Y, positionXyz.Z });
        return SavedPlayerState.UpdateAttributes(blob, new Dictionary<int, int>
        {
            [PlayerAttributeIds.Model] = appearance.Model,
            [PlayerAttributeIds.Level] = appearance.Level,
            [PlayerAttributeIds.Career] = appearance.Career,
            [PlayerAttributeIds.LineFlag] = 1,
            [PlayerAttributeIds.GzsIndex] = gzsIndex,
        });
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
