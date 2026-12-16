using XunXian.Protocol;
using XunXian.Gameplay.Skills;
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

    public (OnlineNpc[] Entered, int[] Left) SyncSight(OnlinePlayer player, double radius)
    {
        var visible = npcs.Where(npc => npc.SceneId == player.SceneId && npc.Line == player.GzsIndex &&
            !npc.CorpseRemoved && (npc.Alive || player.KnownNpcs.Contains(npc.ObjectId)) &&
            Vec3F.DistanceXZ(player.Position, npc.Position) <= radius).ToArray();
        var next = visible.Select(n => n.ObjectId).ToHashSet();
        var left = player.KnownNpcs.Except(next).ToArray();
        var entered = visible.Where(n => !player.KnownNpcs.Contains(n.ObjectId)).ToArray();
        foreach (var npc in entered) npc.Observers.Add(player.AutoId);
        foreach (var id in left)
        {
            npcs.FirstOrDefault(n => n.ObjectId == id)?.Observers.Remove(player.AutoId);
            if (player.OpenLootTargetId == id) player.OpenLootTargetId = 0;
        }
        player.KnownNpcs.Clear();
        player.KnownNpcs.UnionWith(next);
        return (entered, left);
    }

    public void Leave(OnlinePlayer player)
    {
        player.KnownNpcs.Clear();
        player.OpenLootTargetId = 0;
        Release(player.AutoId);
    }

    internal void ResetObserver(OnlinePlayer player)
    {
        foreach (var npc in npcs) npc.Observers.Remove(player.AutoId);
        player.KnownNpcs.Clear();
        player.OpenLootTargetId = 0;
    }

    public void Release(int id)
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
        var initial = new List<OnlineNpc>();
        try
        {
            foreach (var spawn in Maps.Populate(map, objects)) initial.Add(Create(scene, line, spawn));
        }
        catch
        {
            foreach (var npc in initial) allocated.Remove(npc.ObjectId);
            throw;
        }
        instances.Add(key, new(map, objects));
        npcs.AddRange(initial);
        return map.Navigation;
    }

    private OnlineNpc Create(int scene, int line, SceneNpc npc)
    {
        var profile = Maps!.Profile(npc.Definition);
        var actor = new SentryActor(Allocate(), profile, WorldMaps.Position(npc.Placement), npc.Generation + 1);
        return new(actor, scene, line, npc);
    }

    public void Defeat(OnlineNpc npc, double now, OnlinePlayer? winner = null, Func<byte[]?>? readSave = null)
    {
        var objects = instances[(npc.SceneId, npc.Line)].Objects;
        LootItem[] items = [];
        try
        {
            if (winner != null && readSave?.Invoke() is { } save && Maps!.WithinLootRange(npc, winner, save, true))
                items = Maps.Roll(npc.TemplateId);
        }
        catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException
            or KeyNotFoundException or ArgumentException or OverflowException)
        {
            Console.Error.WriteLine($"Loot generation failed in scene {npc.SceneId} line {npc.Line} for NPC {npc.ObjectId} template {npc.TemplateId}: {error}");
        }
        if (!objects.RegisterDeath(npc.Spawn.Id, now, items.Length > 0 ? NpcRemains.Loot : NpcRemains.Empty, Maps!.Lifetime)) return;
        npc.Actor.Health = 0;
        npc.Actor.DeadUntil = now + npc.RespawnSeconds;
        npc.Actor.ThreatTargets.Clear();
        npc.Owner = items.Length > 0 ? winner?.CharacterId : null;
        npc.Drops = items;
    }

    public OnlineNpc? OpenLoot(OnlinePlayer player, int id, byte[] save)
    {
        var npc = npcs.FirstOrDefault(n => n.SceneId == player.SceneId && n.Line == player.GzsIndex && n.ObjectId == id);
        return npc is { Alive: false, CorpseRemoved: false, Drops.Length: > 0 } &&
            npc.Owner == player.CharacterId && npc.Observers.Contains(player.AutoId) &&
            Maps!.WithinLootRange(npc, player, save, false) ? npc : null;
    }

    public ServerMessage[] Collect(OnlinePlayer player, int id, byte[] save, Action<byte[]> write, double now)
    {
        if (OpenLoot(player, id, save) is not {} npc) return [];
        var grant = Maps!.PrepareLoot(npc, save);
        write(grant.Save);
        npc.Drops = [];
        instances[(npc.SceneId, npc.Line)].Objects.ClearDrop(npc.Spawn.Id, now);
        return grant.Messages;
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
                    n.Observers.Clear();
                    return true;
                });
            foreach (var npc in objects.RespawnDue(now, players(scene, line), instance.Map.Navigation.Resolver.GroundSegment))
                npcs.Add(Create(scene, line, npc));
        }
    }
}
