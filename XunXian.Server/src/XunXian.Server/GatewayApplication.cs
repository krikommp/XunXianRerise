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
    internal static readonly int[] OnlineTableIds = [
        StarterInventory.BoxTable, KnownTableIds.Item, KnownTableIds.Model, KnownTableIds.Career, KnownTableIds.GlobalSetting,
        KnownTableIds.Drop, KnownTableIds.PlayerAttribute, 33, 82, 83, 88, 121, 123, 500, 505, 204, 205, 206, 209,
        .. MethodUnitIndex.MethodUnitInputs, .. SkillCatalog.GroupTables.SelectMany(group => new[] { group, group + 1, group + 2 }),
    ];
    private sealed record LineConfiguration(byte Default, WorldLine[] Lines, TravelRule[]? Travel);
    private sealed record GameplayConfiguration(QuestRule[]? Quests, NpcMotionRule[]? Npcs, SummonRule[]? Summons,
        KillExperienceRule[]? Experience);
    private static readonly JsonSerializerOptions ConfigurationJson = new() { PropertyNameCaseInsensitive = true };
    private WorldResources? resources;
    private ResidentSceneService? service;
    private OnlineScenes? scenes;
    private readonly OfflineControlPlane? controlPlane;
    public NativeGatewayServer Server { get; }
    public OnlineGame Game { get; }

    public GatewayApplication(GatewayOptions opts)
    {
        try
        {
            if (opts.WorldPackPath != null)
            {
                var pack = WorldPack.Verify(opts.WorldPackPath);
                if (opts.SceneId != null && opts.SceneId != pack.Scene) throw new InvalidDataException("scene is outside this world pack");
                opts = opts with { DpkPath = Path.Combine(opts.WorldPackPath, "mb"), SceneRoot = Path.Combine(opts.WorldPackPath, "scn"),
                    SceneId = pack.Scene };
            }
            ResourceCatalog? catalog = string.IsNullOrWhiteSpace(opts.DpkPath) ? null : ResourceCatalog.Read(opts.DpkPath);
            GameplayRuntime? gameplay = null;
            if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
            {
                resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
                if (catalog == null && resources.Names("mb").Contains(TableReader.IndexFile))
                    catalog = ResourceCatalog.Read(resources, "mb");
                var snapshot = WorldResourceSnapshot.Load(resources, mainCatalog: catalog);
                service = new ResidentSceneService(snapshot);
                gameplay = new GameplayRuntime(service);
            }
            scenes = new(opts.SaveDir, (ushort)Math.Clamp(opts.SightRadius, 1, 65535), service);
            controlPlane = CreateControlPlane(opts);
            Game = CreateGame(opts, controlPlane, scenes, catalog, gameplay);
            Server = new NativeGatewayServer(Game);
            foreach (string module in opts.Modules ?? []) Game.Modules.Stage(module);
            Game.Combat.SkillModule = opts.SkillModule;
            Game.Quests.ModuleId = opts.QuestModule;
            if (opts.WorldLinesPath != null)
            {
                var topology = JsonSerializer.Deserialize<LineConfiguration>(File.ReadAllBytes(opts.WorldLinesPath),
                    ConfigurationJson)
                    ?? throw new InvalidDataException("missing world line configuration");
                if (topology.Lines.Any(line => line.Name != null && !GatewayLobby.IsValidLineName(line.Name)))
                    throw new InvalidDataException("world line name must fit a GBK short string");
                Game.Lines = new WorldLines(topology.Lines, topology.Default, topology.Travel);
            }
            if (opts.GameplayRulesPath != null)
            {
                var rules = JsonSerializer.Deserialize<GameplayConfiguration>(File.ReadAllBytes(opts.GameplayRulesPath), ConfigurationJson)
                    ?? throw new InvalidDataException("missing gameplay configuration");
                Game.Quests.Rules = new OnlineQuestRules(rules.Quests ?? []);
                Game.Combat.ConfigureNpcMotion(rules.Npcs ?? []);
                Game.Combat.ConfigureSummons(rules.Summons ?? []);
                Game.Parties.ConfigureExperience(rules.Experience ?? []);
            }
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private static OfflineControlPlane CreateControlPlane(GatewayOptions opts)
    {
        var database = opts.CharacterDatabase == null ? null : new SqliteCharacterStore(opts.CharacterDatabase);
        try { return new OfflineControlPlane(opts.SaveDir, database); }
        catch
        {
            database?.Dispose();
            throw;
        }
    }

    private static OnlineGame CreateGame(GatewayOptions opts, OfflineControlPlane controlPlane, OnlineScenes scenes,
        ResourceCatalog? dpkCatalog, GameplayRuntime? gameplay)
    {
        if (dpkCatalog == null && (opts.SceneRoot != null || opts.SceneNavigationPath != null))
            throw new ArgumentException("scene resources require main tables (--dpk or --world)");
        TableManager? dpkTables = null;
        FieldCombatEngine? fieldCombat = null;
        ItemUseRuntime? itemUseRuntime = null;
        HashSet<int>? syncAttributeIds = null;
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null;

        if (dpkCatalog != null)
        {
            dpkTables = dpkCatalog.OpenTableManager(OnlineTableIds);
            fieldCombat = new FieldCombatEngine(dpkTables);
            var itemTables = TableSet.Load(dpkCatalog.ReadBlob, [KnownTableIds.Item, .. ItemUseRuntime.TableIds]);
            itemUseRuntime = new ItemUseRuntime(dpkCatalog, itemTables.Manager);

            syncAttributeIds = dpkTables.Table(KnownTableIds.PlayerAttribute).ByKey
                .Where(entry => new PlayerAttributeTableRow(entry.Value).SyncOnEntry)
                .Select(entry => entry.Key).ToHashSet();
            tableRowLookup = (tableId, rowKey) =>
                dpkTables.Table(tableId).ByKey.TryGetValue(rowKey, out var r) ? r.Cells : null;
        }

        var game = new OnlineGame(controlPlane,
            scenes: scenes.Resolve,
            clientSyncAttributeIds: syncAttributeIds,
            tables: tableRowLookup,
            field: fieldCombat,
            itemUse: itemUseRuntime,
            gameplay: gameplay)
        {
            DisconnectRetentionSeconds = opts.ReconnectSeconds
        };

        try
        {
            if (dpkCatalog == null || dpkTables == null) return game;
            game.Combat.ConfigureSkills(new OnlineSkillRules(dpkCatalog, dpkTables));
            game.Combat.ConfigureSkillCatalog(new SkillCatalog(dpkTables), WorldDefines.MetresPerYard(dpkCatalog));
            game.Combat.ConfigureCompiledDamage(dpkCatalog);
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
                game.World.Maps = maps;
                if (opts.SceneId is ushort id)
                {
                    if (opts.SceneNavigationPath != null && !maps.MatchesNavigation(id, opts.SceneNavigationPath))
                        throw new InvalidDataException($"navigation directory does not match scene {id}");
                    game.World.Enter(id, 1);
                }
                if (maps.StartScene(opts.ServerType) is ushort start)
                {
                    if (maps.Available(start))
                        game.Characters.Setup = NewCharacterSetup.FromTables(start, maps.StartPosition(start), dpkTables);
                    else Console.Error.WriteLine($"Missing initial scene {start}, character creation unavailable");
                }
            }
            return game;
        }
        catch
        {
            game.Dispose();
            throw;
        }
    }

    public void Dispose()
    {
        try
        {
            try { Game?.Dispose(); }
            finally { controlPlane?.Dispose(); }
        }
        finally
        {
            scenes?.Dispose();
            service?.Dispose();
            resources?.Dispose();
        }
    }
}
