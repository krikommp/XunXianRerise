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

public static partial class GatewayRunner
{
    public static int Run(string[] args)
    {
        var opts = ParseOptions(args);
        if (opts.ShowHelp)
        {
            Console.WriteLine(Usage);
            return 0;
        }

        WorldResources? resources = null;
        ResidentSceneService? sceneService = null;
        GameplayRuntime? gameplay = null;
        ItemUseRuntime? itemUseRuntime = null;
        ResourceCatalog? dpkCatalog = null;
        TableManager? dpkTables = null;
        SkillCatalog? dpkSkills = null;
        FieldCombatEngine? fieldCombat = null;
        HashSet<int>? syncAttributeIds = null;
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null;

        if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
        {
            resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
            var snapshot = WorldResourceSnapshot.Load(resources);
            sceneService = new ResidentSceneService(snapshot);
            gameplay = new GameplayRuntime(sceneService);
            itemUseRuntime = new ItemUseRuntime(snapshot, 1);
        }

        if (!string.IsNullOrWhiteSpace(opts.DpkPath))
        {
            dpkCatalog = ResourceCatalog.Read(opts.DpkPath);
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
            dpkSkills = new SkillCatalog(dpkTables);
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

        var dynamicScenes = new Dictionary<(ushort SceneId, byte Host), SavedScene>();
        SavedScene? initialScene = null;
        try
        {
            var plane = new OfflineControlPlane(opts.SaveDir);
            ushort radius = (ushort)Math.Clamp(opts.SightRadius, 1, 65535);
            SavedScene? ResolveScene(ushort sceneId, byte gzsIndex)
            {
                if (string.IsNullOrWhiteSpace(opts.SaveDir)) return null;
                var key = (sceneId, gzsIndex);
                if (!dynamicScenes.TryGetValue(key, out var found))
                {
                    var template = new SceneTemplate(sceneId, gzsIndex, radius);
                    string sceneDir = Path.Combine(opts.SaveDir, $"scene-{sceneId}-{gzsIndex}");
                    found = sceneService != null
                        ? sceneService.GetOrCreateSavedScene(sceneDir, template, 1)
                        : new SavedScene(sceneDir, template, 1);
                    dynamicScenes[key] = found;
                }
                return found;
            }

            if (!string.IsNullOrWhiteSpace(opts.SaveDir) && opts.SceneId.HasValue)
            {
                initialScene = ResolveScene(opts.SceneId.Value, 1);
            }

            var server = new NativeGatewayServer(
                plane,
                initialScene,
                dpkSkills ?? gameplay?.Skills,
                sceneResolver: ResolveScene,
                clientSyncAttributeIds: syncAttributeIds,
                tableRowLookup: tableRowLookup,
                fieldEngine: fieldCombat,
                itemUseRuntime: itemUseRuntime);

            if (dpkCatalog != null && dpkTables != null)
                server.Handlers.Combat.ConfigureSkills(new OnlineSkillRules(dpkCatalog, dpkTables));

            if (dpkCatalog != null && dpkTables != null)
            {
                string? root = opts.SceneRoot;
                if (opts.SceneNavigationPath != null)
                    root ??= Directory.GetParent(Path.TrimEndingDirectorySeparator(opts.SceneNavigationPath))?.Parent?.FullName;
                if (root == null && opts.WorldRoot != null && Directory.Exists(Path.Combine(opts.WorldRoot, "scn")))
                    root = Path.Combine(opts.WorldRoot, "scn");
                if (root != null)
                {
                    var maps = new WorldMaps(dpkCatalog, dpkTables, root);
                    server.Handlers.Combat.World.Maps = maps;
                    if (opts.SceneId is ushort id) maps.Load(id);
                    if (maps.StartScene(opts.ServerType) is ushort start && maps.Available(start))
                        server.Handlers.Lobby.CharacterSetup = new(start, maps.StartPosition(start),
                            new TableSet(dpkTables, new Dictionary<int, int>(), new Dictionary<string, string>(),
                                new Dictionary<int, IReadOnlyList<string>>()));
                }
            }
            using var stopSignal = new ManualResetEventSlim(false);
            Console.CancelKeyPress += (_, e) =>
            {
                e.Cancel = true;
                stopSignal.Set();
            };

            using var hostWrapper = RunHostBlocking(server, gameplay, opts, stopSignal);
            return 0;
        }
        finally
        {
            if (sceneService != null) sceneService.Dispose();
            else
            {
                foreach (var s in dynamicScenes.Values) s.Dispose();
            }
            resources?.Dispose();
        }
    }

    private static IDisposable RunHostBlocking(
        NativeGatewayServer server,
        GameplayRuntime? gameplay,
        GatewayOptions opts,
        ManualResetEventSlim stopSignal)
    {
        var host = new NativeGatewayHost(server, gameplay, opts.Host, opts.Port)
        {
            SightRadius = opts.SightRadius,
        };
        var lines = new List<LocalLineHost>();
        try
        {
            host.Start();
            foreach (int port in opts.LinePorts ?? []) lines.Add(new LocalLineHost(port,host.BoundPort));
            foreach (var line in lines) Console.WriteLine($"LINE READY 127.0.0.1:{line.Port}");
            Console.WriteLine($"GATEWAY READY {opts.Host}:{host.BoundPort}");
            stopSignal.Wait();
            host.StopAsync().GetAwaiter().GetResult();
            return new AsyncDisposableAdapter(host);
        }
        catch { host.DisposeAsync().AsTask().GetAwaiter().GetResult(); throw; }
        finally { foreach (var line in lines) line.Dispose(); }
    }

    private sealed class AsyncDisposableAdapter(IAsyncDisposable inner) : IDisposable
    {
        public void Dispose() => inner.DisposeAsync().AsTask().GetAwaiter().GetResult();
    }
}
