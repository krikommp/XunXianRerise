using XunXian.Gameplay.Skills;

namespace XunXian.Gateway.Session;

public sealed record GatewaySceneBinding(int SceneId, int SceneAutoId, int GzsIndex, Vec3F DefaultSpawn);

public sealed class GatewaySceneRegistry
{
    private readonly Dictionary<int, GatewaySceneBinding> scenes = [];

    public void Register(GatewaySceneBinding binding) => scenes[binding.SceneId] = binding;

    public GatewaySceneBinding? Resolve(int sceneId) => scenes.GetValueOrDefault(sceneId);
}
