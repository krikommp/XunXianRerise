using XunXian.Gameplay.Skills;
using XunXian.Runtime.Combat;

namespace XunXian.Gateway.Session;

public sealed class GatewayNpcEntity
{
    public SentryActor Actor { get; set; }
    public int SceneId { get; }
    public string Name { get; }
    public ulong NavId { get; }
    public int? DropTableId { get; }
    public double RespawnSeconds { get; }
    public bool CorpseRemoved { get; set; }
    public List<(byte Slot, int TemplateId, int Quantity)> PendingDrops { get; } = [];

    public GatewayNpcEntity(
        SentryActor actor,
        int sceneId,
        string name,
        ulong navId = 1,
        int? dropTableId = null,
        double respawnSeconds = 5.0)
    {
        Actor = actor;
        SceneId = sceneId;
        Name = name;
        NavId = navId;
        DropTableId = dropTableId;
        RespawnSeconds = respawnSeconds;
    }

    public Vec3F Position => Actor.Position;
    public int ObjectId => Actor.ObjectId;
    public int TemplateId => Actor.Profile.TemplateId;
    public int Level => Actor.Profile.Level;
}
