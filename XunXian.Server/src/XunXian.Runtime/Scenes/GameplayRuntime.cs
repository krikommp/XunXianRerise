using XunXian.Gameplay.Skills;
using XunXian.Scripting.Compiler;
using XunXian.Scripting.Vm;

namespace XunXian.Runtime.Scenes;

public sealed record OnlineEventNotice(int EventId, string NoticeText, double EmittedAt);

public sealed record GameplayTickSummary(long StepIndex, int FiredTimers, int ActiveScenes, int DispatchedNotices);

public sealed class GameplayRuntime
{
    private readonly Dictionary<string, PixelProgram> registeredScripts = new(StringComparer.Ordinal);
    private readonly Queue<OnlineEventNotice> pendingNotices = new();

    public ResidentSceneService SceneService { get; }
    public SkillCatalog Skills { get; }
    public WorldScriptHost ScriptHost { get; }
    public long StepIndex { get; private set; }

    public GameplayRuntime(ResidentSceneService sceneService)
    {
        SceneService = sceneService;
        Skills = new SkillCatalog(sceneService.World.Main.Manager);
        ScriptHost = new WorldScriptHost(tables: sceneService.World.Main.Manager);
    }

    public void RegisterScript(string key, PixelProgram program) =>
        registeredScripts[key] = program;

    public void QueueNotice(int eventId, string text, double at) =>
        pendingNotices.Enqueue(new OnlineEventNotice(eventId, text, at));

    public IReadOnlyList<OnlineEventNotice> DrainNotices()
    {
        var list = new List<OnlineEventNotice>(pendingNotices.Count);
        while (pendingNotices.Count > 0) list.Add(pendingNotices.Dequeue());
        return list;
    }

    public GameplayTickSummary Tick(double now)
    {
        StepIndex++;
        var fired = SceneService.Step(now);
        foreach (var (sceneId, timer) in fired)
        {
            ScriptHost.EnsureScene(sceneId);
            if (registeredScripts.TryGetValue(timer.FunctionName, out var program))
            {
                PixelScriptVm.Execute(program, timer.FunctionName, [sceneId, timer.TimerId], ScriptHost);
            }
        }
        return new GameplayTickSummary(StepIndex, fired.Count, SceneService.Scenes.Count, pendingNotices.Count);
    }
}
