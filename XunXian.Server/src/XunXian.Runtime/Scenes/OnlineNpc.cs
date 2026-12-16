using XunXian.Gameplay.Skills;
using XunXian.Runtime.Combat;

namespace Server;

public sealed class OnlineNpc
{
    public SentryActor Actor { get; }
    public int Line { get; init; }
    public SceneNpc? Spawn { get; init; }
    public HashSet<int> Observers { get; } = [];
    public bool Attackable => Actor.MaxHealth > 0;
    public bool Alive => !Attackable || Actor.IsAlive;
    public int SceneId { get; }
    public string Name { get; }
    public ulong NavId { get; }
    public int? DropTableId { get; }
    public double RespawnSeconds { get; }
    public bool CorpseRemoved { get; set; }
    public List<(byte Slot, int TemplateId, int Quantity)> PendingDrops { get; } = [];

    public OnlineNpc(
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
