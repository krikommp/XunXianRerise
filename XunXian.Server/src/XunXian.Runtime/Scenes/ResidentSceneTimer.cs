namespace XunXian.Runtime.Scenes;

public sealed class ResidentSceneTimerScheduler
{
    private readonly PriorityQueue<(int SceneId, int TimerId), double> queue = new();

    public void Schedule(int sceneId, ResidentTimerEntry timer)
    {
        queue.Enqueue((sceneId, timer.TimerId), timer.NextDueAt);
    }

    public IReadOnlyList<(int SceneId, ResidentTimerEntry Timer)> DrainDue(
        IReadOnlyDictionary<int, ResidentSceneState> scenes,
        double now)
    {
        var fired = new List<(int, ResidentTimerEntry)>();
        while (queue.TryPeek(out var item, out double due) && due <= now)
        {
            queue.Dequeue();
            if (!scenes.TryGetValue(item.SceneId, out var state)) continue;
            if (!state.Timers.TryGetValue(item.TimerId, out var timer)) continue;
            if (Math.Abs(timer.NextDueAt - due) > 1e-9) continue;

            fired.Add((item.SceneId, timer));
            if (timer.Repeating && timer.IntervalSeconds > 0)
            {
                var next = timer with { NextDueAt = due + timer.IntervalSeconds };
                state.Timers[timer.TimerId] = next;
                queue.Enqueue((item.SceneId, timer.TimerId), next.NextDueAt);
            }
            else
            {
                state.Timers.Remove(timer.TimerId);
            }
        }
        return fired;
    }
}
