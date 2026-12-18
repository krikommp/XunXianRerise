using System.Runtime.CompilerServices;
using Server;
using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Runtime.Scenes;

public sealed class CareerStateBag : ICareerState
{
    // Only host-built state belongs here; retaining module types would prevent module unload.
    private readonly Dictionary<Type, ICareerStateComponent> components = [];

    public T? Get<T>() where T : class, ICareerStateComponent => components.GetValueOrDefault(typeof(T)) as T;

    public T GetOrCreate<T>() where T : class, ICareerStateComponent, new()
    {
        var type = typeof(T);
        if (type.IsCollectible || (type.Assembly != typeof(CareerStateBag).Assembly && type.Assembly != typeof(ICareerState).Assembly))
            throw new InvalidOperationException("Career state components must be built into the host.");
        if (Get<T>() is { } current) return current;
        var component = new T();
        components.Add(type, component);
        return component;
    }

    internal void Clear() => components.Clear();
}

public sealed class PlayerCombatActor(OnlinePlayer player) : CombatActor
{
    public ActorRef Ref => new(ActorKind.Player, player.AutoId, player.Generation);
    public int SceneId => player.SceneId;
    public byte Line => checked((byte)player.GzsIndex);
    public Vec3F Position => player.Position;
    public int Career => player.Appearance.Career;
    public bool IsAlive => player.InWorld && player.CombatHealth > 0 && player.DeadAreaId == 0;
    public bool IsDown => false;
    public int Health => player.CombatHealth;
    public int Mana => player.CombatMana;
    public int Rage => player.CombatRage;
    public int Stamina => player.CombatStamina;
    public bool HasState(int group) => player.ActiveStates.Values.Any(state => state.Group == group);
    public ICareerState CareerState => player.CareerState;
}

public sealed class NpcCombatActor(OnlineNpc npc) : CombatActor
{
    public ActorRef Ref => new(ActorKind.Npc, npc.ObjectId, npc.Generation);
    public int SceneId => npc.SceneId;
    public byte Line => checked((byte)npc.Line);
    public Vec3F Position => npc.Position;
    public int Career => 0;
    public bool IsAlive => npc.Alive && npc.Actor.IsAlive;
    public bool IsDown => false;
    public int Health => npc.Actor.Health;
    public int Mana => 0;
    public int Rage => 0;
    public int Stamina => 0;
    public bool HasState(int group) => npc.Actor.Effects.Values.Any(effect => effect.Group == group);
    public ICareerState CareerState => npc.CareerState;
}

public static class OnlineNpcCombatState
{
    private sealed class State
    {
        public long Generation { get; set; }
        public ICareerState CareerState { get; } = new CareerStateBag();
    }

    private static readonly ConditionalWeakTable<OnlineNpc, State> states = new();

    extension(OnlineNpc npc)
    {
        public long Generation => states.GetValue(npc, static _ => new State()).Generation;
        public ICareerState CareerState => states.GetValue(npc, static _ => new State()).CareerState;
        internal void SetGeneration(long generation) => states.GetValue(npc, static _ => new State()).Generation = generation;
    }
}
