using Server;
using XunXian.Resources.World;

namespace XunXian.Runtime.Scenes;

public sealed class ResidentSceneService : IDisposable
{
    private readonly Dictionary<(ushort SceneId, byte Host, uint Instance), SavedScene> savedScenes = [];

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

    public SavedScene GetOrCreateSavedScene(string saveRoot, SceneTemplate template, uint instance = 1)
    {
        var key = (template.SceneId, template.Host, instance);
        if (!savedScenes.TryGetValue(key, out var scene))
        {
            scene = new SavedScene(saveRoot, template, instance);
            savedScenes[key] = scene;
            EnsureScene(template.SceneId, (int)instance);
        }
        return scene;
    }

    public SceneMember TransferPlayer(
        SceneMember member,
        SavedScene fromScene,
        SavedScene toScene,
        ulong accountId,
        (float X, float Y, float Z)? targetPos = null)
    {
        var snapshot = fromScene.Snapshot(member);
        fromScene.Leave(member);
        var updates = new Dictionary<int, object>
        {
            [28] = toScene.Template.SceneId,
            [36] = toScene.Template.Host,
        };
        if (targetPos.HasValue)
        {
            updates[1] = targetPos.Value.X;
            updates[2] = targetPos.Value.Y;
            updates[3] = targetPos.Value.Z;
        }
        var relocated = SaveDelta.Append(snapshot, SaveWriter.Scalars(updates));
        if (!toScene.HasSeed(member.Id))
        {
            toScene.Import(relocated);
        }
        return toScene.Enter(member.Id, accountId);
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

    public void Dispose()
    {
        foreach (var scene in savedScenes.Values)
        {
            scene.Dispose();
        }
        savedScenes.Clear();
    }
}
