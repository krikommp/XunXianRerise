using XunXian.Core;
using XunXian.Protocol;
using XunXian.Gameplay.Skills;
using XunXian.Runtime.Combat;
using XunXian.Runtime.Scenes;

namespace Server;

public sealed class OnlineWorld
{
    private sealed class Instance
    {
        public WorldMap? Map;
        public SceneRefreshObjects? Objects;
        public readonly Dictionary<int, OnlineNpc> NpcsById = [];
        public readonly List<OnlineNpc> Npcs = [];
        public readonly HashSet<int> AllocatedIds = [];
        public int Cursor;
    }
    private readonly Dictionary<(int Scene, int Line), Instance> instances = [];
    private readonly List<OnlineNpc> npcs = [];
    private long nextGeneration;
    public long NextGeneration() => ++nextGeneration;
    public IReadOnlyList<OnlineNpc> Npcs => npcs;
    public IWorldMaps? Maps { get; set; }

    private Instance GetOrCreate(int scene, int line)
    {
        if (!instances.TryGetValue((scene, line), out var instance)) instances.Add((scene, line), instance = new());
        return instance;
    }

    internal IReadOnlyList<OnlineNpc> NpcsInScene(int scene, int line) =>
        instances.TryGetValue((scene, line), out var instance) ? instance.Npcs : [];

    internal OnlineNpc? FindNpc(int scene, int line, int id) =>
        instances.TryGetValue((scene, line), out var instance) ? instance.NpcsById.GetValueOrDefault(id) : null;

    private (int Scene, int Line) LegacyInstance() => instances.Count switch
    {
        0 => (0, 0),
        1 => instances.Keys.Single(),
        _ => throw new InvalidOperationException("specify the scene and line when multiple instances exist")
    };

    public int Allocate()
    {
        var (scene, line) = LegacyInstance();
        return Allocate(scene, line);
    }

    public int Allocate(int scene, int line) => Allocate(GetOrCreate(scene, line));

    private static int Allocate(Instance instance)
    {
        for (int attempt = 0; attempt < ushort.MaxValue; attempt++)
        {
            instance.Cursor = instance.Cursor % ushort.MaxValue + 1;
            if (instance.AllocatedIds.Add(instance.Cursor)) return instance.Cursor;
        }
        throw new InvalidOperationException("scene actor identifiers exhausted");
    }

    public (OnlineNpc[] Entered, int[] Left) SyncSight(OnlinePlayer player, double radius)
    {
        instances.TryGetValue((player.SceneId, player.GzsIndex), out var instance);
        List<int>? left = null;
        foreach (var id in player.KnownNpcs)
        {
            var npc = instance?.NpcsById.GetValueOrDefault(id);
            if (npc != null && Visible(npc)) continue;
            (left ??= []).Add(id);
            npc?.Observers.Remove(player.AutoId);
            if (player.OpenLootTargetId == id) player.OpenLootTargetId = 0;
        }
        if (left != null) player.KnownNpcs.ExceptWith(left);

        List<OnlineNpc>? entered = null;
        if (instance != null)
            foreach (var npc in instance.Npcs)
            {
                if (!npc.Alive || player.KnownNpcs.Contains(npc.ObjectId) || !Visible(npc)) continue;
                player.KnownNpcs.Add(npc.ObjectId);
                npc.Observers.Add(player.AutoId);
                (entered ??= []).Add(npc);
            }
        return (entered?.ToArray() ?? [], left?.ToArray() ?? []);

        bool Visible(OnlineNpc npc) => !npc.CorpseRemoved && Vec3F.DistanceXZ(player.Position, npc.Position) <= radius;
    }

    public void Leave(OnlinePlayer player) => Leave(player, player.SceneId, player.GzsIndex);

    internal void Leave(OnlinePlayer player, int scene, int line)
    {
        player.KnownNpcs.Clear();
        player.OpenLootTargetId = 0;
        Release(scene, line, player.AutoId);
    }

    internal void ResetObserver(OnlinePlayer player)
    {
        foreach (var npc in NpcsInScene(player.SceneId, player.GzsIndex)) npc.Observers.Remove(player.AutoId);
        player.KnownNpcs.Clear();
        player.OpenLootTargetId = 0;
    }

    public void Release(int id)
    {
        var (scene, line) = LegacyInstance();
        Release(scene, line, id);
    }

    public void Release(int scene, int line, int id)
    {
        if (!instances.TryGetValue((scene, line), out var instance) || !instance.AllocatedIds.Remove(id)) return;
        foreach (var npc in instance.Npcs)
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
        var instance = GetOrCreate(scene, line);
        if (instance.Map is { } loaded) return loaded.Navigation;
        var map = Maps.Load(scene);
        var objects = new SceneRefreshObjects();
        var initial = new List<OnlineNpc>();
        try
        {
            foreach (var spawn in Maps.Populate(map, objects)) initial.Add(Create(instance, scene, line, spawn));
        }
        catch
        {
            foreach (var npc in initial) instance.AllocatedIds.Remove(npc.ObjectId);
            throw;
        }
        instance.Map = map;
        instance.Objects = objects;
        foreach (var npc in initial) AddNpc(instance, npc);
        return map.Navigation;
    }

    private void AddNpc(Instance instance, OnlineNpc npc)
    {
        npc.SetGeneration(NextGeneration());
        instance.NpcsById.Add(npc.ObjectId, npc);
        instance.Npcs.Add(npc);
        npcs.Add(npc);
    }

    private void UnindexNpc(Instance instance, OnlineNpc npc)
    {
        instance.NpcsById.Remove(npc.ObjectId);
        npcs.Remove(npc);
        npc.CorpseRemoved = true;
        npc.Observers.Clear();
    }

    private OnlineNpc Create(Instance instance, int scene, int line, SceneNpc npc)
    {
        var profile = Maps!.Profile(npc.Definition);
        var actor = new SentryActor(Allocate(instance), profile, WorldMaps.Position(npc.Placement), npc.Generation + 1);
        return new(actor, scene, line, npc);
    }

    internal bool MoveNpc(OnlineNpc npc, Vec3F destination, float distance)
    {
        if (!instances.TryGetValue((npc.SceneId, npc.Line), out var instance) || instance.Map is not { } map) return false;
        var current = npc.Position;
        float gap = Vec3F.DistanceXZ(current, destination);
        if (gap <= .001f || distance <= 0) return false;
        float fraction = Math.Min(1, distance / gap);
        var navigation = map.Navigation;
        if (navigation.ResolveEntry(new RefreshMarker("npc movement", current.X, current.Y, current.Z, "0")) is not { } origin ||
            navigation.Resolver.GroundSegment(origin, new(current.X + fraction * (destination.X - current.X),
                current.Z + fraction * (destination.Z - current.Z))) is not { } landing) return false;
        var point = WorldMaps.Position(landing);
        if (Vec3F.DistanceXZ(current, point) <= .001f) return false;
        npc.Actor.Position = point;
        npc.NavId = landing.NavigationId;
        return true;
    }

    internal OnlineNpc? Summon(OnlinePlayer owner, SummonRule rule, double now, int attack)
    {
        if (owner.Navigation is not { } navigation || navigation.ResolveEntry(
            new RefreshMarker("summon", owner.Position.X, owner.Position.Y, owner.Position.Z, "0")) is not { } point) return null;
        var instance = GetOrCreate(owner.SceneId, owner.GzsIndex);
        var summoned = instance.Npcs.Where(npc => npc.Summoner == owner && npc.TemplateId == rule.Template).ToArray();
        if (summoned.Length >= rule.Limit) RemoveSummon(summoned[0]);
        int health = Math.Max(1, checked((int)(Math.Max(1, owner.MaxHealth) * rule.HealthPercent / 100L)));
        var definition = new NpcDefinition(rule.Template, rule.Appearance, rule.Name, owner.Appearance.Level, null);
        var profile = new SentryProfile(rule.Template, definition.Level, health, attack, 0, [], [], new Dictionary<int, int>());
        var spawn = new SceneNpc(0, new(0, 0, 0), definition, point);
        var npc = new OnlineNpc(new SentryActor(Allocate(instance), profile, WorldMaps.Position(point)), owner.SceneId, owner.GzsIndex, spawn)
        {
            Summoner = owner, ExpiresAt = now + rule.LifetimeSeconds, Summon = rule
        };
        AddNpc(instance, npc);
        return npc;
    }

    internal void ClearSummons(OnlinePlayer owner) => ClearSummons(owner, owner.SceneId, owner.GzsIndex);

    internal void ClearSummons(OnlinePlayer owner, int scene, int line)
    {
        var local = NpcsInScene(scene, line);
        for (int index = local.Count - 1; index >= 0; index--)
            if (local[index].Summoner == owner) RemoveSummon(local[index]);
    }

    internal void RemoveSummon(OnlineNpc npc)
    {
        if (npc.Summoner == null || !instances.TryGetValue((npc.SceneId, npc.Line), out var instance) ||
            !instance.Npcs.Remove(npc)) return;
        npc.Actor.Health = 0;
        UnindexNpc(instance, npc);
        Release(npc.SceneId, npc.Line, npc.ObjectId);
    }

    public void Defeat(OnlineNpc npc, double now, OnlinePlayer? winner = null, Func<byte[]?>? readSave = null)
    {
        var objects = instances[(npc.SceneId, npc.Line)].Objects!;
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
        var npc = FindNpc(player.SceneId, player.GzsIndex, id);
        return npc is { Alive: false, CorpseRemoved: false, Drops.Length: > 0 } &&
            OnlineParties.MayInspect(npc, player.CharacterId) && npc.Observers.Contains(player.AutoId) &&
            Maps!.WithinLootRange(npc, player, save, false) ? npc : null;
    }

    public ServerMessage[] Collect(OnlinePlayer player, int id, byte[] save, Action<byte[]> write, double now)
    {
        if (OpenLoot(player, id, save) is not {} npc) return [];
        var grant = Maps!.PrepareLoot(npc, save);
        write(grant.Save);
        npc.Drops = [];
        instances[(npc.SceneId, npc.Line)].Objects!.ClearDrop(npc.Spawn.Id, now);
        return grant.Messages;
    }

    public void Tick(double now, Func<int,int,IEnumerable<NpcFreePosition>> players)
    {
        foreach (var ((scene, line), instance) in instances)
        {
            if (instance.Objects is not { } objects || instance.Map is not { } map) continue;
            if (objects.RemoveDue(now) != 0)
                instance.Npcs.RemoveAll(npc =>
                {
                    if (npc.Summoner != null || objects.Contains(npc.Spawn.Id)) return false;
                    UnindexNpc(instance, npc);
                    instance.AllocatedIds.Remove(npc.ObjectId);
                    return true;
                });
            foreach (var npc in objects.RespawnDue(now, players(scene, line), map.Navigation.Resolver.GroundSegment))
                AddNpc(instance, Create(instance, scene, line, npc));
        }
    }
}
