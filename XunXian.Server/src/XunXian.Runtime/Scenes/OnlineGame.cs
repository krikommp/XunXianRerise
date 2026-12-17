using XunXian.Core;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Protocol;
using XunXian.Persistence;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Scripting.Modules;

namespace XunXian.Runtime.Scenes;

public sealed record WorldDelivery(OnlinePlayer Target, ServerMessage Message);
public readonly record struct CastIntent(ushort SkillId, ushort TargetId);
public readonly record struct MovementIntent(bool StartsMovement, bool StopsMovement, Vec3F Position, ulong AreaId,
    bool Predicted = false);
public sealed record OnlineEntry(OnlinePlayer Player, byte[] Save, IReadOnlyList<WorldDelivery> Deliveries)
{
    public PlayerCreate Appearance => OnlineMovement.BuildPlayerCreate(Player);
}

public sealed partial class OnlineGame : IDisposable
{
    private readonly Dictionary<ulong, OnlinePlayer> online = [];
    private readonly Dictionary<OnlinePlayer, double> disconnectDeadlines = [];
    private readonly Dictionary<OnlinePlayer, double> exitDeadlines = [];
    private readonly Dictionary<ulong, (byte HomeLine, ulong? Guild)> residence = [];
    private readonly OnlineMovement movement;
    private readonly Func<ushort, byte, SavedScene?>? scenes;
    private readonly Func<int, int, IReadOnlyList<string>?>? tables;
    private readonly Func<double> now;
    private readonly OfflineControlPlane storage;
    private long lastFrame = long.MinValue;
    private double nextCheckpoint;
    private long nextSessionEpoch;

    public OnlineCombat Combat { get; }
    public CharacterDirectory Characters { get; }
    public OnlineQuests Quests { get; }
    public OnlineParties Parties { get; }
    public WorldModules Modules { get; } = new([typeof(IOnlineSkillRules).Assembly, typeof(WorldClock).Assembly]);
    public ModuleRuntime ModuleRuns { get; }
    public SceneSightSync Sight { get; }
    public WorldLines? Lines { get; set; }
    public IReadOnlyCollection<OnlinePlayer> Players => online.Values;
    public double Time => now();
    public double CombatExitSeconds { get; set; } = 60;

    public OnlineGame(OfflineControlPlane storage, SceneSightSync? sight = null, FieldCombatEngine? field = null,
        Func<ushort, byte, SavedScene?>? scenes = null, Func<int, int, IReadOnlyList<string>?>? tables = null,
        Func<double>? now = null, Func<int, int>? draw = null, ItemUseRuntime? itemUse = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null, GameplayRuntime? gameplay = null)
    {
        this.storage = storage;
        Sight = sight ?? new SceneSightSync();
        this.scenes = scenes;
        this.tables = tables;
        this.itemUse = itemUse;
        this.clientSyncAttributeIds = clientSyncAttributeIds;
        this.gameplay = gameplay;
        Characters = new(storage);
        this.now = now ?? (() => storage.GameTime);
        Combat = new(field, storage, this.now, draw ?? Random.Shared.Next);
        Combat.ModuleCatalog = Modules;
        Quests = new(storage, Modules);
        Parties = new(storage);
        ModuleRuns = new(Modules);
        Combat.Parties = Parties;
        Combat.RecordKill = Quests.RecordKill;
        Combat.Hostile = (a, b) => Home(a) is not { } first || Home(b) is not { } second ||
            first.Faction != second.Faction;
        movement = new(Sight, Combat);
    }

    public OnlineEntry? Enter(OnlinePlayer player, byte[] save, double sight, byte? selectedLine = null)
    {
        if (online.ContainsKey(player.CharacterId) || Players.Any(onlinePlayer => onlinePlayer.AccountId == player.AccountId) ||
            !OfflineCharacters.IsOwnedSave(save, player.AccountId, player.CharacterId))
            return null;
        var expected = storage.ReadCharacter(player.AccountId, player.CharacterId);
        if (expected == null || !expected.Save.SequenceEqual(save)) return null;
        player.Restore(save, tables);
        byte storedLine = checked((byte)player.GzsIndex);
        byte line = selectedLine ?? storedLine;
        if (!MaySelect(line, checked((ushort)player.SceneId), storedLine)) return null;
        player.GzsIndex = line;
        if (line != storedLine) save = player.LocatedSave(save);
        var world = Combat.World;
        if (world.Maps is { } maps && !maps.Available(player.SceneId)) return null;
        var navigation = world.Enter(player.SceneId, player.GzsIndex);
        player.Navigation = navigation;
        player.MoveMethod = 1;
        if (navigation != null)
        {
            var point = player.Position;
            if (navigation.ResolveEntry(new RefreshMarker("player entry", point.X, point.Y, point.Z, "0")) is not { } placement)
                return null;
            player.AreaId = placement.NavigationId;
            player.Position = WorldMaps.Position(placement);
            if (player.Position != point) save = player.LocatedSave(save);
        }

        var scene = scenes?.Invoke(checked((ushort)player.SceneId), checked((byte)player.GzsIndex));
        int actor = world.Allocate();
        try
        {
            player.Join(scene, save);
            if (line != storedLine) storage.UpdateCharacter(expected, save, expected.Residence ?? new(storedLine, null));
        }
        catch
        {
            player.Detach();
            world.Release(actor);
            throw;
        }
        player.AutoId = actor;
        player.SessionEpoch = checked(++nextSessionEpoch);
        player.InWorld = true;
        online.Add(player.CharacterId, player);
        if (expected.Timing != null) Combat.RestoreTiming(player, expected.Timing, now());
        residence.TryAdd(player.CharacterId, (expected.Residence?.HomeLine ?? storedLine, expected.Residence?.Guild));

        var deliveries = new List<WorldDelivery>();
        UpdateSight(player, sight, deliveries);
        Combat.SyncTiming(player, now(), deliveries);
        return new(player, save, deliveries);
    }

    private OnlineEntry? Resume(ulong account, ulong character, byte[] save, double sight, byte? selectedLine)
    {
        if (!online.TryGetValue(character, out var player) || player.AccountId != account ||
            !OfflineCharacters.IsOwnedSave(save, account, character) || (selectedLine != null && selectedLine != player.GzsIndex))
            return null;
        var snapshot = player.LocatedSave(save);
        player.SessionEpoch = checked(++nextSessionEpoch);
        disconnectDeadlines.Remove(player);
        exitDeadlines.Remove(player);
        Sight.RemoveObserver(character);
        Combat.World.ResetObserver(player);
        var deliveries = new List<WorldDelivery>();
        UpdateSight(player, sight, deliveries);
        Combat.SyncTiming(player, now(), deliveries);
        return new(player, snapshot, deliveries);
    }

    private void Hold(OnlinePlayer player, double seconds)
    {
        disconnectDeadlines.TryAdd(player, now() + seconds);
        exitDeadlines.Remove(player);
    }

    public IReadOnlyList<WorldDelivery> RequestExit(OnlinePlayer player)
    {
        if (!Registered(player)) return [];
        if (player.InFight && CombatExitSeconds > 0)
        {
            exitDeadlines.TryAdd(player, now() + CombatExitSeconds);
            return [];
        }
        return FinishExit(player);
    }

    private IReadOnlyList<WorldDelivery> FinishExit(OnlinePlayer player)
    {
        SaveSession(player);
        return [.. Leave(player), new(player, new GmsEndGameReply(true))];
    }

    public void SaveSession(OnlinePlayer player)
    {
        if (!Registered(player)) return;
        var current = storage.ReadCharacter(player.AccountId, player.CharacterId)
            ?? throw new InvalidDataException("missing owned character on leave");
        var updated = player.LocatedSave(current.Save);
        var timing = storage.UsesDatabase ? Combat.TimingFor(player, now()) : null;
        bool timingChanged = timing != null && (current.Timing == null ||
            !timing.Buffs.SequenceEqual(current.Timing.Buffs) || !timing.Cooldowns.SequenceEqual(current.Timing.Cooldowns));
        if (timingChanged || !updated.SequenceEqual(current.Save))
            storage.UpdateCharacter(current, updated, timing: timingChanged ? timing : null);
    }

    private IReadOnlyList<WorldDelivery> ExpireDisconnected(double time)
    {
        var deliveries = new List<WorldDelivery>();
        foreach (var (player, expiry) in disconnectDeadlines.ToArray())
        {
            if (expiry > time) continue;
            try { SaveSession(player); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
            {
                disconnectDeadlines[player] = time + 1;
                Console.Error.WriteLine($"Disconnect save failed for character {player.CharacterId}: {error.Message}");
                continue;
            }
            deliveries.AddRange(Leave(player));
        }
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Leave(OnlinePlayer player)
    {
        if (!Registered(player)) return [];
        var deliveries = new List<WorldDelivery>();
        movement.RemoveFromSight(player, Players, deliveries);
        Combat.World.ClearSummons(player);
        Combat.World.Leave(player);
        disconnectDeadlines.Remove(player);
        exitDeadlines.Remove(player);
        online.Remove(player.CharacterId);
        player.Detach();
        player.AutoId = 0;
        player.InWorld = false;
        player.Navigation = null;
        player.RageClock = new();
        player.InFight = false;
        player.RecoverySecond = null;
        player.Yaw = 0;
        player.OnlineCast = null;
        player.SkillApproach = null;
        player.ClearSkillProjectiles();
        player.SkillRageStates.Clear();
        player.ActiveStates.Clear();
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Transfer(OnlinePlayer player, ushort scene, Vec3F point, double sight)
    {
        if (!Registered(player)) return [];
        var current = storage.ReadCharacter(player.AccountId, player.CharacterId)
            ?? throw new InvalidDataException("missing owned character");
        return Transfer(player, scene, point, current.Save, blob => storage.UpdateCharacter(current, blob), sight);
    }

    private IReadOnlyList<WorldDelivery> Transfer(OnlinePlayer player, ushort scene, Vec3F point,
        byte[] currentSave, Action<byte[]> persist, double sight, byte? targetLine = null)
    {
        byte line = targetLine ?? checked((byte)player.GzsIndex);
        if (!Registered(player) || !MaySelect(line, scene, checked((byte)player.GzsIndex)) ||
            !float.IsFinite(point.X) || !float.IsFinite(point.Y) || !float.IsFinite(point.Z) ||
            (Combat.World.Maps is { } maps && !maps.Available(scene))) return [];
        var navigation = Combat.World.Enter(scene, line);
        ulong area = 0;
        if (navigation != null)
        {
            if (navigation.ResolveEntry(new RefreshMarker("transfer", point.X, point.Y, point.Z, "0")) is not { } placement)
                return [];
            point = WorldMaps.Position(placement);
            area = placement.NavigationId;
        }
        var destination = scenes?.Invoke(scene, line);
        int actor = Combat.World.Allocate();
        try { player.Transfer(destination, scene, point, currentSave, persist, line); }
        catch
        {
            Combat.World.Release(actor);
            throw;
        }
        var deliveries = new List<WorldDelivery>();
        movement.RemoveFromSight(player, Players, deliveries);
        Combat.World.ClearSummons(player);
        Combat.World.Leave(player);
        player.AutoId = actor;
        player.Yaw = 0;
        player.OnlineCast = null;
        player.SkillApproach = null;
        player.ClearSkillProjectiles();
        player.Navigation = navigation;
        player.AreaId = area;
        deliveries.Add(new(player, new SceneInit(scene, 1, (ushort)actor, point.X, point.Z, 0)));
        deliveries.Add(new(player, OnlineMovement.BuildPlayerCreate(player)));
        if (player.UsesNativeWorldFeatures) deliveries.Add(new(player, new CharacterCreateFollowup((ushort)actor)));
        UpdateSight(player, sight, deliveries);
        return deliveries;
    }

    public bool MaySelect(byte line, ushort map, byte storedLine) =>
        Lines?.Allows(line, map) ?? (line != 0 && line == storedLine);

    public LineKey? Home(OnlinePlayer player) => residence.TryGetValue(player.CharacterId, out var binding)
        ? Lines?.Key(binding.HomeLine) : null;

    public bool SetGuild(OnlinePlayer player, ulong? guild, LineKey? line = null)
    {
        if (!Registered(player) || !residence.TryGetValue(player.CharacterId, out var binding) ||
            (guild != null && (guild == 0 || line == null || Home(player) != line))) return false;
        if (storage.UsesDatabase)
        {
            var current = storage.ReadCharacter(player.AccountId, player.CharacterId)
                ?? throw new InvalidDataException("missing owned character");
            storage.UpdateCharacter(current, player.LocatedSave(current.Save), new(binding.HomeLine, guild));
        }
        residence[player.CharacterId] = (binding.HomeLine, guild);
        return true;
    }

    public IReadOnlyList<WorldDelivery> Travel(OnlinePlayer player, int ruleId, double sight, bool changeHome = false)
    {
        if (!Registered(player) || Lines?.Route(ruleId) is not { } rule || player.CombatHealth <= 0 ||
            rule.SourceLine != player.GzsIndex || rule.SourceMap != player.SceneId ||
            Vec3F.DistanceXZ(player.Position, rule.Entrance) > rule.Radius ||
            !residence.TryGetValue(player.CharacterId, out var binding) || (changeHome && binding.Guild != null))
            return [];
        var current = storage.ReadCharacter(player.AccountId, player.CharacterId)
            ?? throw new InvalidDataException("missing owned character");
        var deliveries = Transfer(player, rule.TargetMap, rule.Landing, current.Save,
            updated => storage.UpdateCharacter(current, updated, changeHome ? new(rule.TargetLine, null) : new(binding.HomeLine, binding.Guild)),
            sight, rule.TargetLine);
        if (changeHome && deliveries.Count != 0) residence[player.CharacterId] = (rule.TargetLine, null);
        return deliveries;
    }

    private IReadOnlyList<WorldDelivery> StepFrame(double time, double sight)
    {
        long frame = checked((long)Math.Floor(time * 1000 / WorldClock.StepMs));
        if (frame <= lastFrame) return [];
        lastFrame = frame;
        var deliveries = new List<WorldDelivery>();
        var publication = Modules.Publish();
        if (publication.Error != null) Console.Error.WriteLine($"World module update refused: {publication.Error}");
        foreach (var output in ModuleRuns.Advance(frame))
        {
            if (output.Result.NoticeId is not int notice) continue;
            foreach (var player in Players.Where(player => (output.Scene == 0 || player.SceneId == output.Scene) &&
                (output.Line == null || player.GzsIndex == output.Line)))
                deliveries.Add(new(player, new SceneText(notice)));
        }
        deliveries.AddRange(ExpireDisconnected(time));
        if (gameplay != null)
        {
            gameplay.Tick(time);
            // Resident-script announcements are global. Module notices above may target a scene or line.
            foreach (var notice in gameplay.DrainNotices())
                foreach (var player in Players)
                    deliveries.Add(new(player, new SceneText(notice.EventId)));
        }
        movement.Advance(Players, time, sight, deliveries);
        var approaches = Players.Where(p => p.SkillApproach != null).ToArray();
        deliveries.AddRange(Combat.TickWorldCombat(Players, time, sight));
        foreach (var player in approaches) movement.SyncSightForMove(player, Players, sight, deliveries);
        foreach (var (player, due) in exitDeadlines.ToArray())
        {
            if (player.InFight && time < due) continue;
            try { deliveries.AddRange(FinishExit(player)); }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException)
            { Console.Error.WriteLine($"Exit failed for character {player.CharacterId}: {error.Message}"); }
        }
        if (storage.UsesDatabase && time >= nextCheckpoint)
        {
            nextCheckpoint = time + 1;
            foreach (var player in Players)
            {
                try { SaveSession(player); }
                catch (Exception error) when (error is IOException or InvalidDataException)
                { Console.Error.WriteLine($"Position checkpoint failed for character {player.CharacterId}: {error.Message}"); }
            }
            try { storage.CheckpointTime(); }
            catch (IOException error) { Console.Error.WriteLine($"Clock checkpoint failed: {error.Message}"); }
        }
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Move(OnlinePlayer player, MovementIntent intent, double sight)
    {
        if (!Registered(player)) return [];
        var deliveries = movement.HandleMove(player, intent, Players, sight, now()).ToList();
        Combat.SyncNpcSight(player, sight, deliveries);
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Cast(OnlinePlayer player, CastIntent intent, double sight) =>
        Registered(player) ? Combat.HandleSkillCast(player, intent, Players, sight) : [];

    public IReadOnlyList<WorldDelivery> SelectTarget(OnlinePlayer player, ushort target, double sight) =>
        Registered(player) ? Combat.HandleTargetSelection(player, target, Players, sight) : [];

    public IReadOnlyList<WorldDelivery> ChangeMoveMethod(OnlinePlayer player, byte method, double sight) =>
        Registered(player) ? movement.HandleMoveMethod(player, method, Players, sight) : [];

    public IReadOnlyList<WorldDelivery> CancelState(OnlinePlayer player, ushort serial) =>
        Registered(player) ? Combat.HandleCancelState(player, serial) : [];

    public IReadOnlyList<WorldDelivery> OpenLoot(OnlinePlayer player, ushort target) =>
        Registered(player) ? Combat.HandleLootInteract(player, target) : [];

    public IReadOnlyList<WorldDelivery> TakeLoot(OnlinePlayer player) =>
        Registered(player) ? Combat.HandleLootTakeAll(player) : [];

    public IReadOnlyList<WorldDelivery> AcceptQuest(OnlinePlayer player, ushort quest) =>
        Registered(player) && player.CombatHealth > 0 ? Quests.Accept(player, quest) : [];

    public IReadOnlyList<WorldDelivery> CompleteQuest(OnlinePlayer player, ushort quest) =>
        Registered(player) && player.CombatHealth > 0 ? Quests.Complete(player, quest) : [];

    public bool ForceSummonTarget(OnlinePlayer player, ushort summon, ushort target, double sight) =>
        Registered(player) && Combat.ForceSummonTarget(player, summon, target, sight);

    public IReadOnlyList<WorldDelivery> AssignPartyLoot(OnlinePlayer player, ushort corpse, ulong recipient) =>
        Registered(player) ? Combat.AssignLoot(player, corpse, recipient, Players) : [];

    public IReadOnlyList<WorldDelivery> RollPartyLoot(OnlinePlayer player, ushort corpse) =>
        Registered(player) ? Combat.RollLoot(player, corpse, Players) : [];

    public IReadOnlyList<WorldDelivery> Revive(OnlinePlayer player, double sight)
    {
        if (!Registered(player)) return [];
        var deliveries = Combat.HandleReviveAtPortal(player).ToList();
        if (deliveries.Count == 0) return deliveries;
        UpdateSight(player, sight, deliveries);
        foreach (var viewer in Players.Where(p => p != player && p.SharesScene(player) &&
            Vec3F.DistanceXZ(p.Position, player.Position) <= sight))
        {
            deliveries.Add(new(viewer, new RevivalMove((ushort)player.AutoId,
                player.Position.X, player.Position.Y, player.Position.Z, player.AreaId)));
            deliveries.Add(new(viewer, new RevivalClear((ushort)player.AutoId)));
        }
        return deliveries;
    }

    private bool Registered(OnlinePlayer player) => online.GetValueOrDefault(player.CharacterId) == player;

    private void UpdateSight(OnlinePlayer player, double sight, List<WorldDelivery> deliveries)
    {
        movement.SyncSightForMove(player, Players, sight, deliveries);
        Combat.SyncNpcSight(player, sight, deliveries);
    }

    public void Dispose()
    {
        foreach (var player in Players)
        {
            player.OnlineCast = null;
            player.SkillApproach = null;
            player.ClearSkillProjectiles();
        }
        Combat.ClearNpcAbilities();
        ModuleRuns.Dispose();
        Modules.Dispose();
    }
}
