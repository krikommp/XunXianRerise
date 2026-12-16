using XunXian.Runtime.Combat;

namespace Server;

public sealed class OnlineWorld
{
    private sealed record Instance(WorldMap Map, SceneRefreshObjects Objects);
    private readonly Dictionary<(int Scene, int Line), Instance> instances = [];
    private readonly HashSet<int> allocated = [];
    private int cursor;
    private readonly List<OnlineNpc> npcs = [];
    public IReadOnlyList<OnlineNpc> Npcs => npcs;
    public IWorldMaps? Maps { get; set; }

    public int Allocate()
    {
        for (int n = 0; n < ushort.MaxValue; n++)
        {
            cursor = cursor % ushort.MaxValue + 1;
            if (allocated.Add(cursor)) return cursor;
        }
        throw new InvalidOperationException("scene actor identifiers exhausted");
    }

    public void Leave(int id)
    {
        if (!allocated.Remove(id)) return;
        foreach (var npc in npcs)
        {
            npc.Observers.Remove(id);
            npc.Actor.ThreatTargets.Remove(id);
            if (npc.Actor.FirstAttackerId == id) npc.Actor.FirstAttackerId = null;
            if (npc.Actor.TauntTargetId == id) npc.Actor.TauntTargetId = null;
        }
    }

    public SceneNavigation? Enter(int scene, int line)
    {
        if (Maps == null) return null;
        var key = (scene, line);
        if (instances.TryGetValue(key, out var instance)) return instance.Map.Navigation;
        var map = Maps.Load(scene);
        var objects = new SceneRefreshObjects();
        var initial = Maps.Populate(map, objects).Select(n => Create(scene, line, n)).ToArray();
        instances.Add(key, new(map, objects));
        npcs.AddRange(initial);
        return map.Navigation;
    }

    private OnlineNpc Create(int scene, int line, SceneNpc npc)
    {
        var actor = new SentryActor(Allocate(), Maps!.Profile(npc.Definition), WorldMaps.Position(npc.Placement), npc.Generation + 1);
        return new(actor, scene, line, npc);
    }

    public void Defeat(OnlineNpc npc, double now, OnlinePlayer? winner = null, byte[]? save = null)
    {
        var objects = instances[(npc.SceneId, npc.Line)].Objects;
        var items = winner != null && save != null && Maps!.WithinLootRange(npc, winner, save, true)
            ? Maps.Roll(npc.TemplateId) : [];
        if (!objects.RegisterDeath(npc.Spawn.Id, now, items.Length > 0 ? NpcRemains.Loot : NpcRemains.Empty, Maps!.Lifetime)) return;
        npc.Actor.Health = 0;
        npc.Actor.DeadUntil = now + npc.RespawnSeconds;
        npc.Actor.ThreatTargets.Clear();
        npc.Owner = winner?.CharacterId;
        npc.Drops = items;
    }

    public OnlineNpc? OpenLoot(OnlinePlayer player, int id, byte[] save)
    {
        var npc = npcs.FirstOrDefault(n => n.SceneId == player.SceneId && n.Line == player.GzsIndex && n.ObjectId == id);
        return npc is { Alive: false, CorpseRemoved: false, Drops.Length: > 0 } &&
            npc.Owner == player.CharacterId && npc.Observers.Contains(player.AutoId) &&
            Maps!.WithinLootRange(npc, player, save, false) ? npc : null;
    }

    public byte[][] Collect(OnlinePlayer player, int id, byte[] save, Action<byte[]> write, double now)
    {
        if (OpenLoot(player, id, save) is not {} npc) return [];
        var grant = Maps!.PrepareLoot(npc, save);
        write(grant.Save);
        npc.Drops = [];
        instances[(npc.SceneId, npc.Line)].Objects.ClearDrop(npc.Spawn.Id, now);
        return grant.Packets;
    }

    public void Tick(double now, Func<int,int,IEnumerable<NpcFreePosition>> players)
    {
        foreach (var ((scene, line), instance) in instances)
        {
            var objects = instance.Objects;
            if (objects.RemoveDue(now) != 0)
                npcs.RemoveAll(n =>
                {
                    if (n.SceneId != scene || n.Line != line || objects.Contains(n.Spawn.Id)) return false;
                    allocated.Remove(n.ObjectId);
                    n.CorpseRemoved = true;
                    return true;
                });
            foreach (var npc in objects.RespawnDue(now, players(scene, line), instance.Map.Navigation.Resolver.GroundSegment))
                npcs.Add(Create(scene, line, npc));
        }
    }
}
