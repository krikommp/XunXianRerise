namespace Server;

public sealed record GatewayOptions(
    string Host,
    int Port,
    string? SaveDir,
    string? WorldRoot,
    string? DpkPath,
    ushort? SceneId,
    double SightRadius,
    bool ShowHelp, int[]? LinePorts = null, string? SceneNavigationPath = null, int ServerType = 0, string? SceneRoot = null,
    string? WorldLinesPath = null, double ReconnectSeconds = 60, string? CharacterDatabase = null,
    string? WorldPackPath = null, string? GameplayRulesPath = null,
    string[]? Modules = null, string[]? DevelopmentProjects = null, string? SkillModule = null, string? QuestModule = null,
    string? ModuleReleasePath = null, string? BackupDirectory = null, int BackupIntervalSeconds = 3600);

public static partial class GatewayRunner
{
    public const string Usage =
        "gateway [--host 127.0.0.1] [--port 7000] [--line-port <local-udp-port>] [--world-lines <json>] [--reconnect-seconds 60] [--saves <dir> | --character-db <sqlite>] [--backup-directory <dir>] [--backup-interval-seconds 3600] [--world <dir>] [--world-pack <dir> | --dpk <path> --scenes <scn-dir>] [--gameplay-rules <json>] [--module <dll>] [--module-release <json>] [--develop-module <csproj>] [--skill-module <id>] [--quest-module <id>] [--scene-id <id>] [--scene-navigation <area-dir>] [--server-type <type>] [--sight-radius 60]";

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
        string? sceneRoot = null;
        string? worldLines = null;
        string? characterDatabase = null;
        string? worldPack = null;
        string? gameplayRules = null;
        var modules = new List<string>();
        var devProjects = new List<string>();
        string? skillModule = null;
        string? questModule = null;
        string? moduleRelease = null;
        string? backupDirectory = null;
        int backupInterval = 3600;
        double reconnectSeconds = 60;
        double sightRadius = 60.0;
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
                case "--character-db" when i + 1 < args.Length:
                    characterDatabase = args[++i];
                    break;
                case "--backup-directory" when i + 1 < args.Length:
                    backupDirectory = args[++i];
                    break;
                case "--backup-interval-seconds" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out backupInterval) || backupInterval is < 1 or > 365 * 24 * 60 * 60)
                        throw new ArgumentException("invalid --backup-interval-seconds");
                    break;
                case "--world" when i + 1 < args.Length:
                    worldRoot = args[++i];
                    break;
                case "--world-lines" when i + 1 < args.Length:
                    worldLines = args[++i];
                    break;
                case "--world-pack" when i + 1 < args.Length:
                    worldPack = args[++i];
                    break;
                case "--gameplay-rules" when i + 1 < args.Length:
                    gameplayRules = args[++i];
                    break;
                case "--module" when i + 1 < args.Length:
                    modules.Add(args[++i]);
                    break;
                case "--develop-module" when i + 1 < args.Length:
                    devProjects.Add(args[++i]);
                    break;
                case "--skill-module" when i + 1 < args.Length:
                    skillModule = args[++i];
                    break;
                case "--quest-module" when i + 1 < args.Length:
                    questModule = args[++i];
                    break;
                case "--module-release" when i + 1 < args.Length:
                    moduleRelease = args[++i];
                    break;
                case "--reconnect-seconds" when i + 1 < args.Length:
                    if (!double.TryParse(args[++i], System.Globalization.CultureInfo.InvariantCulture, out reconnectSeconds) ||
                        !double.IsFinite(reconnectSeconds) || reconnectSeconds < 0)
                        throw new ArgumentException("invalid --reconnect-seconds");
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
                case "--scenes" when i + 1 < args.Length:
                    sceneRoot = args[++i];
                    break;
                case "--sight-radius" when i + 1 < args.Length:
                    if (!double.TryParse(args[++i], out sightRadius) || !double.IsFinite(sightRadius) || sightRadius <= 0)
                        throw new ArgumentException("invalid --sight-radius");
                    break;
                default:
                    throw new ArgumentException($"unknown gateway option: {args[i]} | {Usage}");
            }
        }
        if (lines.Count > 0 && (host != "127.0.0.1" || lines.Contains(port)))
            throw new ArgumentException("line entry requires a separate loopback gateway");
        if (sceneNavigationPath != null && !sceneId.HasValue)
            throw new ArgumentException("--scene-navigation requires --scene-id");
        if (saveDir != null && characterDatabase != null)
            throw new ArgumentException("--character-db and --saves are mutually exclusive");
        if (backupDirectory != null && characterDatabase == null)
            throw new ArgumentException("--backup-directory requires --character-db");
        if (worldPack != null && (dpkPath != null || sceneRoot != null || sceneNavigationPath != null || worldRoot != null))
            throw new ArgumentException("--world-pack supplies its own main tables and scene resources");
        return new GatewayOptions(host, port, saveDir, worldRoot, dpkPath, sceneId, sightRadius, showHelp,
            lines.ToArray(), sceneNavigationPath, serverType, sceneRoot, worldLines, reconnectSeconds, characterDatabase, worldPack,
            gameplayRules, modules.ToArray(), devProjects.ToArray(), skillModule, questModule, moduleRelease, backupDirectory, backupInterval);
    }

}
