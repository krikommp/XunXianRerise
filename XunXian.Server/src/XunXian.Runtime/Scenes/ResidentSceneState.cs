namespace XunXian.Runtime.Scenes;

public sealed record ResidentTimerEntry(int TimerId, int ScriptId, string FunctionName, double IntervalSeconds, double NextDueAt, bool Repeating);

public sealed class ResidentSceneState
{
    public int SceneId { get; }
    public int SceneAutoId { get; }
    public Dictionary<int, long> DwordTemps { get; } = [];
    public Dictionary<int, string> StringTemps { get; } = [];
    public Dictionary<int, ResidentTimerEntry> Timers { get; } = [];
    public HashSet<int> ActivePlayers { get; } = [];

    public ResidentSceneState(int sceneId, int sceneAutoId)
    {
        SceneId = sceneId;
        SceneAutoId = sceneAutoId;
    }

    public void SetDwordTemp(int key, long value) => DwordTemps[key] = value;

    public long GetDwordTemp(int key, long defaultValue = 0) =>
        DwordTemps.TryGetValue(key, out long val) ? val : defaultValue;
}
