using XunXian.Gameplay.Skills;

namespace XunXian.Runtime.Scenes;

public sealed record GameplayTickSummary(long StepIndex, int FiredTimers, int ActiveScenes);

public sealed class GameplayRuntime
{
    public ResidentSceneService SceneService { get; }
    public SkillCatalog Skills { get; }
    public long StepIndex { get; private set; }

    public GameplayRuntime(ResidentSceneService sceneService)
    {
        SceneService = sceneService;
        Skills = new SkillCatalog(sceneService.World.Main.Manager);
    }

    public GameplayTickSummary Tick(double now)
    {
        StepIndex++;
        var fired = SceneService.Step(now);
        return new GameplayTickSummary(StepIndex, fired.Count, SceneService.Scenes.Count);
    }
}
