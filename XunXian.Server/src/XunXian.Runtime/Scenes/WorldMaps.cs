using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;

namespace Server;

public sealed record WorldMap(SceneNavigation Navigation, RefreshMarkers Markers, int[] Areas);

public sealed class WorldMaps(ResourceCatalog catalog, TableManager tables, string root)
{
    private readonly SceneAreaIndex index = SceneAreaIndex.FromTables(tables.Table(123), tables.Table(121));
    private readonly Dictionary<int, WorldMap> maps = [];
    internal readonly NpcDefinitions Definitions = new(catalog);
    internal readonly NpcLifetime Lifetime = WorldDefines.Lifetime(catalog);
    private readonly DropRoll drops = new(new DropTables(catalog), Random.Shared.Next);

    public ushort? StartScene(int serverType) =>
        ushort.TryParse(catalog.Lookup(137, serverType, 1).Text, out ushort id) && id > 0 ? id : null;

    private string DirectoryFor(int scene) => ResourceCatalog.MemberPath(Path.GetFullPath(root),
        TableReader.ResourcePath(index.Scenes[scene].SceneRow.Cells[0]));

    public bool Available(int scene) => index.Scenes.ContainsKey(scene) && Directory.Exists(DirectoryFor(scene));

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

    internal static Vec3F Position(RefreshPlacement p) => new((float)p.Point.X, (float)p.Height, (float)p.Point.Z);

    internal LootItem[] Roll(int template) => drops.Roll(template);

    internal IEnumerable<SceneNpc> Populate(WorldMap map, SceneRefreshObjects objects)
    {
        var random = new RefreshRandom(Random.Shared.NextInt64());
        foreach (var area in map.Areas.Distinct())
        {
            var batch = AreaRefreshTable.ReadAll(catalog, area, map.Markers, map.Navigation.Resolver.Resolve, true);
            if (batch.Status == "missing_file")
            {
                Console.Error.WriteLine($"area {area}: no NPC refresh file");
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
    }

    internal SentryProfile Profile(NpcDefinition npc)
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
