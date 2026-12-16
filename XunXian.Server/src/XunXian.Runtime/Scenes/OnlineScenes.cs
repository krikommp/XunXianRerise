using XunXian.Runtime.Scenes;

namespace Server;

public sealed class OnlineScenes(string? saves, ushort radius, ResidentSceneService? service) : IDisposable
{
    private readonly Dictionary<(ushort, byte), SavedScene> standalone = [];

    public SavedScene? Resolve(ushort scene, byte line)
    {
        if (string.IsNullOrWhiteSpace(saves)) return null;
        var directory = Path.Combine(saves, $"scene-{scene}-{line}");
        var template = new SceneTemplate(scene, line, radius);
        if (service != null) return service.GetOrCreateSavedScene(directory, template);
        if (!standalone.TryGetValue((scene, line), out var instance))
            standalone.Add((scene, line), instance = new SavedScene(directory, template, 1));
        return instance;
    }

    public void Dispose()
    {
        foreach (var scene in standalone.Values) scene.Dispose();
        standalone.Clear();
    }
}
