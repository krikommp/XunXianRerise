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

public sealed record GatewayOptions(
    string Host,
    int Port,
    string? SaveDir,
    string? WorldRoot,
    string? DpkPath,
    ushort? SceneId,
    double SightRadius,
    bool SpawnSentry,
    bool ShowHelp, int[]? LinePorts = null, string? SceneNavigationPath = null, int ServerType = 0, int SentryLevel = 3);

public static class GatewayRunner
{
    public const string Usage =
        "gateway [--host 127.0.0.1] [--port 7000] [--line-port <local-udp-port>] [--saves <dir>] [--world <dir>] [--dpk <path>] [--scene-id <id>] [--scene-navigation <area-dir>] [--server-type <type>] [--sight-radius 60] [--spawn-sentry] [--sentry-level <1..100>]";

    public static GatewayOptions ParseOptions(string[] args)
    {
        string host = "127.0.0.1";
        int port = 7000;
        var lines = new HashSet<int>();
        string? saveDir = null;
        string? worldRoot = null;
        string? dpkPath = null;
        ushort? sceneId = null;
        string? sceneNavigationPath = null;
        int serverType = 0;
        int sentryLevel = 3;
        double sightRadius = 60.0;
        bool spawnSentry = false;
        bool showHelp = false;

        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--help" or "-h":
                    showHelp = true;
                    break;
                case "--host" when i + 1 < args.Length:
                    host = args[++i];
                    break;
                case "--line-port" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i],out var line) || line is < 1 or > 65535 || line % 4 != 0 || !lines.Add(line))
                        throw new ArgumentException("invalid --line-port");
                    break;
                case "--port" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out port) || port is < 0 or > 65535)
                        throw new ArgumentException("invalid --port");
                    break;
                case "--saves" when i + 1 < args.Length:
                    saveDir = args[++i];
                    break;
                case "--world" when i + 1 < args.Length:
                    worldRoot = args[++i];
                    break;
                case "--dpk" when i + 1 < args.Length:
                    dpkPath = args[++i];
                    break;
                case "--scene-id" when i + 1 < args.Length:
                    if (!ushort.TryParse(args[++i], out ushort parsedScene) || parsedScene == 0)
                        throw new ArgumentException("invalid --scene-id");
                    sceneId = parsedScene;
                    break;
                case "--scene-navigation" when i + 1 < args.Length:
                    sceneNavigationPath = args[++i];
                    break;
                case "--server-type" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out serverType) || serverType < 0)
                        throw new ArgumentException("invalid --server-type");
                    break;
                case "--sentry-level" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out sentryLevel) || sentryLevel is < 1 or > 100)
                        throw new ArgumentException("invalid --sentry-level");
                    break;
                case "--sight-radius" when i + 1 < args.Length:
                    if (!double.TryParse(args[++i], out sightRadius) || !double.IsFinite(sightRadius) || sightRadius <= 0)
                        throw new ArgumentException("invalid --sight-radius");
                    break;
                case "--spawn-sentry":
                    spawnSentry = true;
                    break;
                default:
                    throw new ArgumentException($"unknown gateway option: {args[i]} | {Usage}");
            }
        }
        if (lines.Count > 0 && (host != "127.0.0.1" || lines.Contains(port)))
            throw new ArgumentException("line entry requires a separate loopback gateway");
        if (sceneNavigationPath != null && !sceneId.HasValue)
            throw new ArgumentException("--scene-navigation requires --scene-id");
        return new GatewayOptions(host, port, saveDir, worldRoot, dpkPath, sceneId, sightRadius, spawnSentry, showHelp,
            lines.ToArray(), sceneNavigationPath, serverType, sentryLevel);
    }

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
        TrialCombatEngine? trialCombat = null;
        FieldCombatEngine? fieldCombat = null;
        HashSet<int>? syncAttributeIds = null;
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null;

        if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
        {
            resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
            var snapshot = WorldResourceSnapshot.Load(resources);
            sceneService = new ResidentSceneService(snapshot);
            gameplay = new GameplayRuntime(sceneService);
            try { itemUseRuntime = new ItemUseRuntime(snapshot, 1); } catch { }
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
                33, 82, 83, 88, 204, 205, 206, 209,
                .. MethodUnitIndex.MethodUnitInputs,
                .. SkillCatalog.GroupTables.SelectMany(group => new[] { group, group + 1, group + 2 }),
            ]);
            dpkSkills = new SkillCatalog(dpkTables);
            trialCombat = new TrialCombatEngine(dpkTables);
            trialCombat.Skills[4001] = new TrialSkill(4001, CooldownSeconds: 1, RangeMetres: 20f, BaseAmount: 22, ResourceCost: 13, DamageKind: 1, 0, 0, 0, 0);
            trialCombat.Skills[3001] = new TrialSkill(3001, CooldownSeconds: 1, RangeMetres: 20f, BaseAmount: 100, ResourceCost: 0, DamageKind: 0, 0, 0, 0, 0);
            trialCombat.Skills[4028] = new TrialSkill(4028, CooldownSeconds: 1, RangeMetres: 0f, BaseAmount: 0, ResourceCost: 10, DamageKind: 1, 0, 0, 0, 0);
            trialCombat.Skills[2025] = new TrialSkill(2025, CooldownSeconds: 1, RangeMetres: 0f, BaseAmount: 0, ResourceCost: 10, DamageKind: 1, 0, 0, 0, 0);
            trialCombat.Skills[5009] = new TrialSkill(5009, CooldownSeconds: 1, RangeMetres: 20f, BaseAmount: 15, ResourceCost: 10, DamageKind: 1, 0, 0, 0, 0);
            trialCombat.Skills[4012] = new TrialSkill(4012, CooldownSeconds: 1, RangeMetres: 20f, BaseAmount: 15, ResourceCost: 10, DamageKind: 1, 0, 0, 0, 0);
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
                combatEngine: trialCombat,
                sceneResolver: ResolveScene,
                clientSyncAttributeIds: syncAttributeIds,
                tableRowLookup: tableRowLookup,
                fieldEngine: fieldCombat,
                itemUseRuntime: itemUseRuntime);

            if (dpkCatalog != null && dpkTables != null)
                server.Handlers.Combat.ConfigureSkills(new OnlineSkillRules(dpkCatalog, dpkTables));

            var entryNavigation = opts.SceneNavigationPath != null ? SceneNavigation.Load(opts.SceneNavigationPath) : null;
            if (entryNavigation != null && opts.SceneId is ushort navigationScene)
                server.Handlers.Lobby.EntryNavigation = (navigationScene, entryNavigation);
            if (entryNavigation != null && dpkCatalog != null && dpkTables != null)
            {
                var setup = LoadCharacterSetup(dpkCatalog, dpkTables, opts, entryNavigation);
                server.Handlers.Lobby.CharacterSetup = setup;
                Console.WriteLine(FormattableString.Invariant($"CREATION READY type={opts.ServerType} scene={setup.SceneId} position=({setup.Position.X},{setup.Position.Y},{setup.Position.Z})"));
            }

            if (opts.SpawnSentry)
            {
                int sentryScene = opts.SceneId ?? 80;
                var spawnPos = sentryScene == 133
                    ? new Vec3F(662f, 348.6f, 472f)
                    : new Vec3F(2458f, 14f, 1341f);
                var profile = new SentryProfile(
                    TemplateId: 25124,
                    Level: opts.SentryLevel,
                    MaxHealth: opts.SentryLevel == 3 ? 40 : 40 * opts.SentryLevel / 3,
                    BaseAttack: 15,
                    AggroRangeMetres: 20f,
                    Bands: [new AttackBand(0f, 30f, [6010, 6011])],
                    Rules: [],
                    CooldownsSeconds: new Dictionary<int, int> { [6010] = 1, [6011] = 1 });
                ulong navigationId = 1;
                if (entryNavigation != null)
                {
                    var marker = new RefreshMarker("sentry", spawnPos.X, spawnPos.Y, spawnPos.Z, "0");
                    if (entryNavigation.ResolveEntry(marker) is not { } placement)
                        throw new InvalidDataException($"sentry spawn has no navigation area in scene {sentryScene}");
                    navigationId = placement.NavigationId;
                    spawnPos = new Vec3F((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
                }
                string sentryName = opts.SentryLevel == 3 ? "妖魔哨兵" : $"{opts.SentryLevel}级妖魔哨兵";
                server.Handlers.Combat.SpawnNpc(sentryScene, profile, spawnPos, sentryName, navId: navigationId, dropTableId: null, respawnSeconds: 2.0);
                Console.WriteLine($"SENTRY READY scene={sentryScene} template={profile.TemplateId} level={profile.Level} navigation=0x{navigationId:X16}");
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

    private static NewCharacterSetup LoadCharacterSetup(ResourceCatalog catalog, TableManager tables,
        GatewayOptions opts, SceneNavigation navigation)
    {
        const int InitialSceneTable = 137, SceneTable = 123, SceneStartMarkerColumn = 16;
        if (!ushort.TryParse(catalog.Lookup(InitialSceneTable, opts.ServerType, 1).Text, out ushort sceneId) || sceneId == 0)
            throw new InvalidDataException($"no initial scene configured for server type {opts.ServerType}");

        var map = Path.GetDirectoryName(Path.TrimEndingDirectorySeparator(Path.GetFullPath(opts.SceneNavigationPath!)))!;
        var sceneDirectory = catalog.Lookup(SceneTable, sceneId, 0).Text;
        if (opts.SceneId != sceneId || !string.Equals(Path.GetFileName(map), sceneDirectory, StringComparison.Ordinal))
            throw new InvalidDataException($"configured initial scene {sceneId} requires navigation for {sceneDirectory}");

        var alias = catalog.Lookup(SceneTable, sceneId, SceneStartMarkerColumn).Text;
        var markers = new RefreshMarkers(File.ReadAllText(Path.Combine(map, "mark.xml")));
        if (string.IsNullOrEmpty(alias) || markers.Group(alias) is not [RefreshMarker marker] ||
            navigation.ResolveEntry(marker) is not { } placement)
            throw new InvalidDataException($"scene {sceneId} has no unique navigable start marker {alias}");

        var position = new Vec3F((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
        return new(sceneId, position, new TableSet(tables, new Dictionary<int, int>(),
            new Dictionary<string, string>(), new Dictionary<int, IReadOnlyList<string>>()));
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
