using Server;
using XunXian.Resources.World;

namespace XunXian.Runtime.Scenes;

public sealed class ResidentSceneService
{
    public WorldResourceSnapshot World { get; }
    public WorldClock Clock { get; } = new();
    public Dictionary<int, ResidentSceneState> Scenes { get; } = [];
    public ResidentSceneTimerScheduler Timers { get; } = new();

    public ResidentSceneService(WorldResourceSnapshot world) => World = world;

    public ResidentSceneState EnsureScene(int sceneId, int sceneAutoId)
    {
        if (!Scenes.TryGetValue(sceneId, out var state))
        {
            state = new ResidentSceneState(sceneId, sceneAutoId);
            Scenes[sceneId] = state;
        }
        return state;
    }

    public void RegisterTimer(int sceneId, ResidentTimerEntry timer)
    {
        if (!Scenes.TryGetValue(sceneId, out var state))
            throw new KeyNotFoundException($"scene {sceneId} not initialized");
        state.Timers[timer.TimerId] = timer;
        Timers.Schedule(sceneId, timer);
    }

    public IReadOnlyList<(int SceneId, ResidentTimerEntry Timer)> Step(double now) =>
        Timers.DrainDue(Scenes, now);
}
