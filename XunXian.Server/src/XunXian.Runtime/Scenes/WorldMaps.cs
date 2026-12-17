using XunXian.Core;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;

namespace Server;

public sealed record WorldMap(SceneNavigation Navigation, RefreshMarkers Markers, int[] Areas);

public interface IWorldMaps
{
    bool Available(int scene);
    WorldMap Load(int scene);
    Vec3F StartPosition(int scene);
    IEnumerable<SceneNpc> Populate(WorldMap map, SceneRefreshObjects objects);
    SentryProfile Profile(NpcDefinition npc);
    NpcLifetime Lifetime { get; }
    LootItem[] Roll(int template);
    bool WithinLootRange(OnlineNpc npc, OnlinePlayer player, byte[] save, bool reward);
    LootGrant PrepareLoot(OnlineNpc npc, byte[] save);
}

public sealed class WorldMaps(ResourceCatalog catalog, TableManager tables, string root, Func<long>? refreshSeed = null,
    Func<int, int>? dropDraw = null) : IWorldMaps
{
    private readonly SceneAreaIndex index = SceneAreaIndex.FromTables(tables.Table(123), tables.Table(121));
    private readonly Dictionary<int, WorldMap> maps = [];
    internal readonly NpcDefinitions Definitions = new(catalog);
    public NpcLifetime Lifetime { get; } = WorldDefines.Lifetime(catalog);
    private readonly DropRoll drops = new(new DropTables(catalog), dropDraw ?? Random.Shared.Next);

    public ushort? StartScene(int serverType) =>
        ushort.TryParse(catalog.Lookup(137, serverType, 1).Text, out ushort id) && id > 0 ? id : null;

    private string DirectoryFor(int scene) => ResourceCatalog.MemberPath(Path.GetFullPath(root),
        SourceDirectory(scene));

    internal string SourceDirectory(int scene) => TableReader.ResourcePath(index.Scenes[scene].SceneRow.Cells[0]);

    public bool MatchesNavigation(int scene, string directory) => index.Scenes.ContainsKey(scene) &&
        string.Equals(Path.Combine(DirectoryFor(scene), "area"), Path.TrimEndingDirectorySeparator(Path.GetFullPath(directory)),
            OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);

    public bool Available(int scene)
    {
        if (maps.ContainsKey(scene)) return true;
        if (!index.Scenes.ContainsKey(scene)) return false;
        try
        {
            var directory = DirectoryFor(scene);
            return File.Exists(Path.Combine(directory, "mark.xml")) && Directory.Exists(Path.Combine(directory, "area"));
        }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
    }

    public WorldMap Load(int scene)
    {
        if (maps.TryGetValue(scene, out var found)) return found;
        if (!Available(scene)) throw new InvalidDataException($"missing scene resources for {scene}");
        var directory = DirectoryFor(scene);
        var navigation = SceneNavigation.Load(Path.Combine(directory, "area"));
        var markers = new RefreshMarkers(File.ReadAllText(ResourceCatalog.MemberPath(directory, "mark.xml")));
        return maps[scene] = new(navigation, markers, index.Scenes[scene].EffectiveIds);
    }

    public Vec3F StartPosition(int scene)
    {
        var map = Load(scene);
        var alias = catalog.Lookup(123, scene, 16).Text;
        if (string.IsNullOrEmpty(alias) || map.Markers.Group(alias) is not [RefreshMarker marker] ||
            map.Navigation.ResolveEntry(marker) is not {} point)
            throw new InvalidDataException($"scene {scene} has no unique navigable start marker {alias}");
        return Position(point);
    }

    public static Vec3F Position(RefreshPlacement p) => new((float)p.Point.X, (float)p.Height, (float)p.Point.Z);

    public bool WithinLootRange(OnlineNpc npc, OnlinePlayer player, byte[] save, bool reward)
    {
        var range = Definitions.LootRange(save, npc.TemplateId);
        float gap = Vec3F.DistanceXZ(npc.Position, player.Position) - range.PlayerRadius - range.TargetRadius;
        return reward ? gap < WorldDefines.RewardDistance(catalog) : gap <= range.Reach;
    }

    public LootGrant PrepareLoot(OnlineNpc npc, byte[] save) => LootGrant.Prepare(catalog, save,
        DateTimeOffset.UtcNow.ToUnixTimeSeconds(), (ushort)npc.ObjectId, npc.Drops, false);

    public LootItem[] Roll(int template) => drops.Roll(template);

    public IEnumerable<SceneNpc> Populate(WorldMap map, SceneRefreshObjects objects)
    {
        var missing = new List<int>();
        var random = new RefreshRandom(refreshSeed?.Invoke() ?? Random.Shared.NextInt64());
        foreach (var area in map.Areas.Distinct())
        {
            var batch = AreaRefreshTable.ReadAll(catalog, area, map.Markers, map.Navigation.Resolver.Resolve, true);
            if (batch.Status == "missing_file")
            {
                missing.Add(area);
                continue;
            }
            if (batch.Status != "ok") throw new InvalidDataException($"area {area}: {batch.Status}");
            var rows = batch.Entries.Select(e => e.Result.Row).OfType<NpcRefreshRow>().ToArray();
            var draws = random.ForRows(rows);
            var results = FirstNpcDispatch.Run(objects, Definitions, map.Navigation.Navigation, area, rows,
                draws.Candidates, draws.Markers, draws.Directions);
            foreach (var result in results)
                if (result is { State: "initialized", Object: {} npc }) yield return npc;
        }
        if (missing.Count > 0) Console.Error.WriteLine($"No NPC refresh file for areas {string.Join(',', missing)}");
    }

    public SentryProfile Profile(NpcDefinition npc)
    {
        var row = tables.Table(82).ByKey[npc.Template].Cells;
        int Number(string[] cells, int column) => int.TryParse(cells.ElementAtOrDefault(column), out int n) ? n : 0;
        var fight = tables.Table(88).ByKey.GetValueOrDefault(Number(row, 4))?.Cells ?? [];
        List<AttackBand> bands = [];
        if (tables.Table(500).ByKey.TryGetValue(npc.Appearance, out var selection))
        {
            var cells = selection.Cells;
            for (int i = 2; i < Math.Min(42, cells.Length - 3) && Number(cells, i) != 0; i += 4)
            {
                if (Number(cells, i) != 14) continue;
                var options = cells[i + 3].Split('*');
                if (options.Length % 2 != 0) continue;
                var choices = new List<int>();
                for (int k = 0; k < options.Length; k += 2)
                    if (Number(options, k) is > 0 and <= 100 && Number(options, k + 1) > 0)
                        choices.AddRange(Enumerable.Repeat(Number(options, k + 1), Number(options, k)));
                if (choices.Count > 0) bands.Add(new(0, float.PositiveInfinity, choices));
            }
        }
        return new(npc.Template, npc.Level, Number(fight, 24), Number(fight, 27), 0,
            bands, [], new Dictionary<int, int>());
    }
}
