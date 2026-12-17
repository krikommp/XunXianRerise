using XunXian.Core;
using XunXian.Gameplay.Skills;
using XunXian.Runtime.Combat;
using XunXian.Runtime.Scenes;

namespace Server;

public sealed class OnlineNpc(SentryActor actor, int sceneId, int line, SceneNpc spawn)
{
    public SentryActor Actor { get; } = actor;
    public int SceneId { get; } = sceneId;
    public int Line { get; } = line;
    public SceneNpc Spawn { get; } = spawn;
    public HashSet<int> Observers { get; } = [];
    public bool Attackable => Actor.MaxHealth > 0;
    public bool Alive => !Attackable || Actor.IsAlive;
    public string Name => Spawn.Definition.Name;
    public ulong NavId { get; internal set; } = spawn.Placement.NavigationId;
    public int RespawnSeconds => Spawn.RespawnSeconds;
    public bool CorpseRemoved { get; internal set; }
    public LootItem[] Drops { get; internal set; } = [];
    public ulong? Owner { get; internal set; }
    internal OnlineParties.Claim? PartyClaim { get; set; }
    internal OnlinePlayer? Summoner { get; init; }
    internal double ExpiresAt { get; init; }
    internal SummonRule? Summon { get; init; }
    internal bool Returning { get; set; }
    internal int? ForcedTarget { get; set; }
    public Vec3F Position => Actor.Position;
    public int ObjectId => Actor.ObjectId;
    public int TemplateId => Actor.Profile.TemplateId;
    public int Level => Actor.Profile.Level;
}
