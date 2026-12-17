using XunXian.Core;
using XunXian.Protocol;
using XunXian.Gameplay.Skills;
using XunXian.Runtime.Combat;

namespace Server;

sealed class FieldMapFixture(Func<int, LootItem[]>? roll = null) : IWorldMaps
{
    const ulong Rectangle = (1UL << 63) | (1UL << 61) | (1UL << 54);
    public bool Available(int scene) => scene == 1;
    public WorldMap Load(int scene)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write("drt"u8);
        writer.Write(Rectangle);
        writer.Write(0);
        writer.Write((ushort)4096);
        writer.Write((ushort)1);
        var navigation = new SceneNavigation(name => name switch
        {
            "recttree.drt" => stream.ToArray(),
            "sitelist.txt" => "-1 12\n"u8.ToArray(),
            "height.float" => TerrainHeightTests.Plane(),
            _ => throw new InvalidDataException(name)
        });
        return new(navigation, new RefreshMarkers("<Root><Mark><Nodes/></Mark></Root>"), [1]);
    }

    public Vec3F StartPosition(int scene) => new(10, 50, 10);
    public IEnumerable<SceneNpc> Populate(WorldMap map, SceneRefreshObjects objects)
    {
        yield return objects.Initialize(new(1, 1, 0), new(25124, 1, "测试哨兵", 3, 0),
            new("rectangle_bound", "found", Rectangle, new(10, 10)), map.Navigation.Navigation, respawnSeconds: 2).Object!;
    }

    public SentryProfile Profile(NpcDefinition npc) => new(npc.Template, npc.Level, 25, 15, 20, [new(0, 30, [6010])], [], new Dictionary<int, int>());
    public NpcLifetime Lifetime => new(.5f, 1.5f);
    public LootItem[] Roll(int template) => roll == null ? [new(LootItem.Money, 10)] : roll(template);
    public bool WithinLootRange(OnlineNpc npc, OnlinePlayer player, byte[] save, bool reward) =>
        Vec3F.DistanceXZ(npc.Position, player.Position) <= 5;
    public LootGrant PrepareLoot(OnlineNpc npc, byte[] save) => new(SavedPlayerState.UpdateAttributes(save,
        new Dictionary<int, int> { [35] = npc.Drops.Single().Count }), [new LootSlot(checked((ushort)npc.ObjectId), 0, 0, 0)]);
}
