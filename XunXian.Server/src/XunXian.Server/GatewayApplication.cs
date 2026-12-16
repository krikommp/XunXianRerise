using XunXian.Gameplay.Inventory;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Gateway.Server;
using XunXian.Gateway.Session;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;
using System.Text.Json;

namespace Server;

public sealed class GatewayApplication : IDisposable
{
    private sealed record LineConfiguration(byte Default, WorldLine[] Lines, TravelRule[]? Travel);
    private WorldResources? resources;
    private ResidentSceneService? service;
    private OnlineScenes? scenes;
    public NativeGatewayServer Server { get; }
    public GameplayRuntime? Gameplay { get; }

    public GatewayApplication(GatewayOptions opts)
    {
        try
        {
            ResourceCatalog? catalog = string.IsNullOrWhiteSpace(opts.DpkPath) ? null : ResourceCatalog.Read(opts.DpkPath);
            ItemUseRuntime? items = null;
            if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
            {
                resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
                if (catalog == null && resources.Names("mb").Contains(TableReader.IndexFile))
                    catalog = ResourceCatalog.Read(resources, "mb");
                var snapshot = WorldResourceSnapshot.Load(resources, mainCatalog: catalog);
                service = new ResidentSceneService(snapshot);
                Gameplay = new GameplayRuntime(service);
                items = new ItemUseRuntime(snapshot, 1);
            }
            scenes = new(opts.SaveDir, (ushort)Math.Clamp(opts.SightRadius, 1, 65535), service);
            Server = CreateServer(opts, scenes, items, catalog);
            if (opts.WorldLinesPath != null)
            {
                var topology = JsonSerializer.Deserialize<LineConfiguration>(File.ReadAllBytes(opts.WorldLinesPath),
                    new JsonSerializerOptions { PropertyNameCaseInsensitive = true })
                    ?? throw new InvalidDataException("missing world line configuration");
                Server.Handlers.Game.Lines = new WorldLines(topology.Lines, topology.Default, topology.Travel);
            }
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private static NativeGatewayServer CreateServer(GatewayOptions opts, OnlineScenes scenes, ItemUseRuntime? itemUseRuntime,
        ResourceCatalog? dpkCatalog)
    {
        if (dpkCatalog == null && (opts.SceneRoot != null || opts.SceneNavigationPath != null))
            throw new ArgumentException("scene resources require main tables (--dpk or --world)");
        TableManager? dpkTables = null;
        FieldCombatEngine? fieldCombat = null;
        HashSet<int>? syncAttributeIds = null;
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null;

        if (dpkCatalog != null)
        {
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

        var database = opts.CharacterDatabase == null ? null : new SqliteCharacterStore(opts.CharacterDatabase);
        var server = new NativeGatewayServer(
            new OfflineControlPlane(opts.SaveDir, database),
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
            var parent = opts.WorldRoot ?? Path.GetDirectoryName(Path.GetFullPath(opts.DpkPath!));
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
                if (maps.StartScene(opts.ServerType) is ushort start)
                {
                    if (maps.Available(start))
                        server.Handlers.Lobby.CharacterSetup = NewCharacterSetup.FromTables(start, maps.StartPosition(start), dpkTables);
                    else Console.Error.WriteLine($"Missing initial scene {start}, character creation unavailable");
                }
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
