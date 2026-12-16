using XunXian.Gameplay.Inventory;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Session;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace Server;

public sealed class GatewayApplication : IDisposable
{
    private WorldResources? resources;
    private ResidentSceneService? service;
    private OnlineScenes? scenes;
    public NativeGatewayServer Server { get; }
    public GameplayRuntime? Gameplay { get; }

    public GatewayApplication(GatewayOptions opts)
    {
        try
        {
            ItemUseRuntime? items = null;
            if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
            {
                resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
                var snapshot = WorldResourceSnapshot.Load(resources);
                service = new ResidentSceneService(snapshot);
                Gameplay = new GameplayRuntime(service);
                items = new ItemUseRuntime(snapshot, 1);
            }
            scenes = new(opts.SaveDir, (ushort)Math.Clamp(opts.SightRadius, 1, 65535), service);
            Server = CreateServer(opts, scenes, items);
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private static NativeGatewayServer CreateServer(GatewayOptions opts, OnlineScenes scenes, ItemUseRuntime? itemUseRuntime)
    {
        string? dpkPath = opts.DpkPath;
        if (dpkPath == null && opts.WorldRoot != null)
        {
            var pack = Path.Combine(opts.WorldRoot, "mb.dpk");
            var loose = Path.Combine(opts.WorldRoot, "mb");
            if (File.Exists(pack)) dpkPath = pack;
            else if (Directory.Exists(loose)) dpkPath = loose;
        }
        if (dpkPath == null && (opts.SceneRoot != null || opts.SceneNavigationPath != null))
            throw new ArgumentException("scene resources require main tables (--dpk or --world)");
        ResourceCatalog? dpkCatalog = null;
        TableManager? dpkTables = null;
        FieldCombatEngine? fieldCombat = null;
        HashSet<int>? syncAttributeIds = null;
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null;

        if (!string.IsNullOrWhiteSpace(dpkPath))
        {
            dpkCatalog = ResourceCatalog.Read(dpkPath);
            dpkTables = dpkCatalog.OpenTableManager([
                StarterInventory.BoxTable,
                KnownTableIds.Item,
                KnownTableIds.Model,
                KnownTableIds.Career,
                KnownTableIds.GlobalSetting,
                KnownTableIds.Drop,
                GatewayWorldEntry.PlayerAttributeTable,
                33, 82, 83, 88, 121, 123, 500, 505, 204, 205, 206, 209,
                .. MethodUnitIndex.MethodUnitInputs,
                .. SkillCatalog.GroupTables.SelectMany(group => new[] { group, group + 1, group + 2 }),
            ]);
            fieldCombat = new FieldCombatEngine(dpkTables);

            var syncTable = dpkTables.Table(GatewayWorldEntry.PlayerAttributeTable);
            syncAttributeIds = [];
            foreach (var (key, row) in syncTable.ByKey)
            {
                if (row.Cells.Length > 2 && int.TryParse(row.Cells[2], out int syncFlag) && syncFlag != 0)
                {
                    syncAttributeIds.Add(key);
                }
            }
            tableRowLookup = (tableId, rowKey) =>
                dpkTables.Table(tableId).ByKey.TryGetValue(rowKey, out var r) ? r.Cells : null;
        }

        var server = new NativeGatewayServer(
            new OfflineControlPlane(opts.SaveDir),
            sceneResolver: scenes.Resolve,
            clientSyncAttributeIds: syncAttributeIds,
            tableRowLookup: tableRowLookup,
            fieldEngine: fieldCombat,
            itemUseRuntime: itemUseRuntime);

        if (dpkCatalog != null && dpkTables != null)
        {
            server.Handlers.Combat.ConfigureSkills(new OnlineSkillRules(dpkCatalog, dpkTables));
            string? root = opts.SceneRoot;
            if (opts.SceneNavigationPath != null)
                root ??= Directory.GetParent(Path.TrimEndingDirectorySeparator(opts.SceneNavigationPath))?.Parent?.FullName;
            var parent = opts.WorldRoot ?? Path.GetDirectoryName(Path.GetFullPath(dpkPath!));
            if (root == null && parent != null)
                root = new[] { Path.Combine(parent, "resource", "scn"), Path.Combine(parent, "scn") }
                    .FirstOrDefault(Directory.Exists);
            if (root != null)
            {
                var maps = new WorldMaps(dpkCatalog, dpkTables, root);
                server.Handlers.Combat.World.Maps = maps;
                if (opts.SceneId is ushort id)
                {
                    if (opts.SceneNavigationPath != null && !maps.MatchesNavigation(id, opts.SceneNavigationPath))
                        throw new InvalidDataException($"navigation directory does not match scene {id}");
                    server.Handlers.Combat.World.Enter(id, 1);
                }
                if (maps.StartScene(opts.ServerType) is ushort start && !maps.Available(start))
                    Console.Error.WriteLine($"Missing initial scene {start}, character creation unavailable");
                else if (maps.StartScene(opts.ServerType) is ushort initial)
                    server.Handlers.Lobby.CharacterSetup = new(initial, maps.StartPosition(initial),
                        new TableSet(dpkTables, new Dictionary<int, int>(), new Dictionary<string, string>(),
                            new Dictionary<int, IReadOnlyList<string>>()));
            }
        }
        return server;
    }

    public void Dispose()
    {
        scenes?.Dispose();
        service?.Dispose();
        resources?.Dispose();
    }
}
