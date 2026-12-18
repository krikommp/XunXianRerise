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
    private sealed record SavedCursor(int SceneId, int Line, int XBits, int YBits, int ZBits,
        CharacterTiming? Timing, SavedQuestUnit[]? ActiveQuests, double NextDueTime);

    private readonly Dictionary<ulong, OnlinePlayer> online = [];
    private readonly Dictionary<ulong, OnlinePlayer> onlineByAccount = [];
    private readonly Dictionary<(int Scene, int Line), HashSet<OnlinePlayer>> playersByScene = [];
    private readonly Dictionary<ulong, SavedCursor> savedCursors = [];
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

    public OnlineWorld World { get; } = new();
    public OnlineCombat Combat { get; }
    public CharacterDirectory Characters { get; }
    public OnlineQuests Quests { get; }
    public OnlineParties Parties { get; }
    public WorldModules Modules { get; } = new([typeof(IOnlineSkillRules).Assembly, typeof(WorldClock).Assembly]);
    public ModuleRuntime ModuleRuns { get; }
    public SceneSightSync Sight { get; }
    public WorldLines? Lines { get; set; }
    public IReadOnlyCollection<OnlinePlayer> Players => online.Values;
    internal IReadOnlyCollection<OnlinePlayer> PlayersInScene(int sceneId, int line) =>
        playersByScene.TryGetValue((sceneId, line), out var players) ? players : [];

    private IReadOnlyCollection<OnlinePlayer> Peers(OnlinePlayer player) => PlayersInScene(player.SceneId, player.GzsIndex);

    private void AddToScene(OnlinePlayer player)
    {
        var key = (player.SceneId, player.GzsIndex);
        if (!playersByScene.TryGetValue(key, out var players)) playersByScene.Add(key, players = []);
        players.Add(player);
    }

    private void RemoveFromScene(OnlinePlayer player, (int Scene, int Line) key)
    {
        var players = playersByScene[key];
        players.Remove(player);
        if (players.Count == 0) playersByScene.Remove(key);
    }
    public double Time => now();
    public double CombatExitSeconds { get; set; } = 60;
    public double CheckpointIntervalSeconds { get; set; } = 1.0;
    public int MaxCheckpointsPerTick { get; set; } = 32;

    public void FlushPersistence() => storage.FlushPersistence();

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
        Combat = new(field, storage, this.now, draw ?? Random.Shared.Next, World);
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
        if (online.ContainsKey(player.CharacterId) || onlineByAccount.ContainsKey(player.AccountId) ||
            !OfflineCharacters.IsOwnedSave(save, player.AccountId, player.CharacterId))
            return null;
        storage.InvalidateCheckpoint(player.CharacterId);
        var expected = storage.ReadCharacter(player.AccountId, player.CharacterId);
        if (expected == null || !storage.MatchesSnapshot(expected, save)) return null;
        var baseSave = expected.Save;
        var entrySave = storage.UsesDatabase ? SqliteCharacterStore.MaterializeV11(expected) : save;
        player.Restore(entrySave, tables);
        byte storedLine = checked((byte)player.GzsIndex);
        byte line = selectedLine ?? storedLine;
        if (!MaySelect(line, checked((ushort)player.SceneId), storedLine)) return null;
        player.GzsIndex = line;
        var storedPosition = player.Position;
        if (line != storedLine)
        {
            entrySave = player.LocatedSave(entrySave);
            baseSave = storage.UsesDatabase ? player.LocatedSave(baseSave) : entrySave;
        }
        if (World.Maps is { } maps && !maps.Available(player.SceneId)) return null;
        var navigation = World.Enter(player.SceneId, player.GzsIndex);
        player.Navigation = navigation;
        player.MoveMethod = 1;
        if (navigation != null)
        {
            var point = player.Position;
            if (navigation.ResolveEntry(new RefreshMarker("player entry", point.X, point.Y, point.Z, "0")) is not { } placement)
                return null;
            player.AreaId = placement.NavigationId;
            player.Position = WorldMaps.Position(placement);
            if (player.Position != point)
            {
                entrySave = player.LocatedSave(entrySave);
                baseSave = storage.UsesDatabase ? player.LocatedSave(baseSave) : entrySave;
            }
        }

        var scene = scenes?.Invoke(checked((ushort)player.SceneId), checked((byte)player.GzsIndex));
        int actor = World.Allocate(player.SceneId, player.GzsIndex);
        try
        {
            player.Join(scene, entrySave);
            if (line != storedLine) storage.UpdateCharacter(expected, baseSave, expected.Residence ?? new(storedLine, null));
        }
        catch
        {
            player.Detach();
            World.Release(player.SceneId, player.GzsIndex, actor);
            throw;
        }
        player.AutoId = actor;
        player.Generation = World.NextGeneration();
        player.SessionEpoch = checked(++nextSessionEpoch);
        player.InWorld = true;
        online.Add(player.CharacterId, player);
        if (storage.UsesDatabase) player.LoadQuests(expected.Quests ?? CharacterQuests.Empty);
        onlineByAccount.Add(player.AccountId, player);
        AddToScene(player);
        double time = now();
        if (expected.Timing != null) Combat.RestoreTiming(player, expected.Timing, time);
        player.CombatShields.Clear();
        if (expected.Timing?.Shields is { } shields)
            foreach (var shield in shields)
                if (shield.Remaining > 0 && shield.ExpiresAtMs > ToTick(time))
                    player.CombatShields[shield.Group] = (shield.Remaining, shield.ExpiresAtMs);
        if (storage.UsesDatabase)
        {
            var cursor = CreateCursor(player, expected.Timing, player.SnapshotActiveQuests(),
                InitialCheckpointDue(player.CharacterId, time));
            savedCursors[player.CharacterId] = line != storedLine ? cursor : cursor with
            {
                XBits = FloatBits(storedPosition.X),
                YBits = FloatBits(storedPosition.Y),
                ZBits = FloatBits(storedPosition.Z)
            };
        }
        var binding = (expected.Residence?.HomeLine ?? storedLine, expected.Residence?.Guild);
        if (storage.UsesDatabase || expected.Residence != null) residence[player.CharacterId] = binding;
        else residence.TryAdd(player.CharacterId, binding);

        var deliveries = new List<WorldDelivery>();
        UpdateSight(player, sight, deliveries);
        Combat.SyncTiming(player, now(), deliveries);
        return new(player, entrySave, deliveries);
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
        World.ResetObserver(player);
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
        var current = ReadCheckpointBase(player);
        var updated = player.LocatedSave(WithDirtyVitals(player, current));
        double time = now();
        var timing = storage.UsesDatabase ? BuildTiming(player, time) : null;
        bool timingChanged = timing != null && !SameTiming(current.Timing, timing);
        var quests = ChangedQuests(player, current);
        if (timingChanged || quests != null || !updated.SequenceEqual(current.Save))
            storage.UpdateCharacter(current, updated, timing: timingChanged ? timing : null, quests: quests);
        CompleteSynchronousCheckpoint(player, timing, time);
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
        InvalidateCursor(player);
        player.LoadQuests(null);
        var deliveries = new List<WorldDelivery>();
        movement.RemoveFromSight(player, Peers(player), deliveries);
        World.ClearSummons(player, player.SceneId, player.GzsIndex);
        World.Leave(player);
        RemoveFromScene(player, (player.SceneId, player.GzsIndex));
        disconnectDeadlines.Remove(player);
        exitDeadlines.Remove(player);
        online.Remove(player.CharacterId);
        onlineByAccount.Remove(player.AccountId);
        if (storage.UsesDatabase) residence.Remove(player.CharacterId);
        player.ResetWorldState();
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Transfer(OnlinePlayer player, ushort scene, Vec3F point, double sight)
    {
        if (!Registered(player)) return [];
        var current = ReadCheckpointBase(player);
        double time = now();
        var timing = storage.UsesDatabase ? BuildTiming(player, time) : null;
        return Transfer(player, scene, point, WithDirtyVitals(player, current),
            blob => storage.UpdateCharacter(current, blob, timing: timing, quests: ChangedQuests(player, current)),
            sight, timing, time);
    }

    private IReadOnlyList<WorldDelivery> Transfer(OnlinePlayer player, ushort scene, Vec3F point,
        byte[] currentSave, Action<byte[]> persist, double sight, CharacterTiming? timing, double time,
        byte? targetLine = null)
    {
        byte line = targetLine ?? checked((byte)player.GzsIndex);
        if (!Registered(player) || !MaySelect(line, scene, checked((byte)player.GzsIndex)) ||
            !float.IsFinite(point.X) || !float.IsFinite(point.Y) || !float.IsFinite(point.Z) ||
            (World.Maps is { } maps && !maps.Available(scene))) return [];
        var navigation = World.Enter(scene, line);
        ulong area = 0;
        if (navigation != null)
        {
            if (navigation.ResolveEntry(new RefreshMarker("transfer", point.X, point.Y, point.Z, "0")) is not { } placement)
                return [];
            point = WorldMaps.Position(placement);
            area = placement.NavigationId;
        }
        var destination = scenes?.Invoke(scene, line);
        var source = (Scene: player.SceneId, Line: player.GzsIndex);
        int actor = World.Allocate(scene, line);
        try { player.Transfer(destination, scene, point, currentSave, persist, line); }
        catch
        {
            World.Release(scene, line, actor);
            throw;
        }
        CompleteSynchronousCheckpoint(player, timing, time);
        var deliveries = new List<WorldDelivery>();
        movement.RemoveFromSight(player, PlayersInScene(source.Scene, source.Line), deliveries);
        World.ClearSummons(player, source.Scene, source.Line);
        World.Leave(player, source.Scene, source.Line);
        player.AutoId = actor;
        player.Generation = World.NextGeneration();
        player.ResetTransientCombatState();
        player.Navigation = navigation;
        player.AreaId = area;
        if (source != (player.SceneId, player.GzsIndex))
        {
            RemoveFromScene(player, source);
            AddToScene(player);
        }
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
            var current = ReadCheckpointBase(player);
            double time = now();
            var timing = BuildTiming(player, time);
            storage.UpdateCharacter(current, player.LocatedSave(WithDirtyVitals(player, current)), new(binding.HomeLine, guild),
                timing: timing, quests: ChangedQuests(player, current));
            CompleteSynchronousCheckpoint(player, timing, time);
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
        var current = ReadCheckpointBase(player);
        double time = now();
        var timing = storage.UsesDatabase ? BuildTiming(player, time) : null;
        var deliveries = Transfer(player, rule.TargetMap, rule.Landing, WithDirtyVitals(player, current),
            updated => storage.UpdateCharacter(current, updated,
                changeHome ? new(rule.TargetLine, null) : new(binding.HomeLine, binding.Guild),
                timing: timing, quests: ChangedQuests(player, current)),
            sight, timing, time, rule.TargetLine);
        if (changeHome && deliveries.Count != 0) residence[player.CharacterId] = (rule.TargetLine, null);
        return deliveries;
    }

    private static int FloatBits(float value) => BitConverter.SingleToInt32Bits(value);

    private static long ToTick(double time) => (long)(time * 1000);

    private static bool SameTiming(CharacterTiming? a, CharacterTiming? b) =>
        a == null ? b == null : b != null && a.Buffs.SequenceEqual(b.Buffs) && a.Cooldowns.SequenceEqual(b.Cooldowns) &&
            (a.Shields ?? []).SequenceEqual(b.Shields ?? []);

    private CharacterTiming BuildTiming(OnlinePlayer player, double time)
    {
        var timing = Combat.TimingFor(player, time);
        long stamp = ToTick(time);
        var shields = player.CombatShields
            .Where(shield => shield.Value.Remaining > 0 && shield.Value.ExpiresAtMs > stamp)
            .OrderBy(shield => shield.Key)
            .Select(shield => new SavedShield(shield.Key, shield.Value.Remaining, shield.Value.ExpiresAtMs)).ToArray();
        return timing with { Shields = shields.Length == 0 ? null : shields };
    }

    private CharacterSnapshot ReadCheckpointBase(OnlinePlayer player)
    {
        var current = storage.ReadCharacter(player.AccountId, player.CharacterId)
            ?? throw new InvalidDataException("missing owned character");
        DrainFailedCheckpoints();
        return current;
    }

    private byte[] WithDirtyVitals(OnlinePlayer player, CharacterSnapshot current)
    {
        if (player.VitalsDirtyVersion <= player.SavedVitalsVersion) return current.Save;
        var vitals = player.CaptureVitals();
        var materialized = storage.Materialize(current);
        var updated = SavedPlayerState.UpdateAttributes(materialized, new Dictionary<int, int>
        {
            [PlayerAttributeIds.Health] = vitals.Health,
            [PlayerAttributeIds.Mana] = vitals.Mana,
            [PlayerAttributeIds.Rage] = vitals.Rage,
            [PlayerAttributeIds.CurrentStamina] = vitals.Stamina
        });
        return updated.AsSpan().SequenceEqual(materialized) ? current.Save : updated;
    }

    private static bool SameActiveQuests(SavedQuestUnit[]? previous, SavedQuestUnit[]? current)
    {
        if (previous == null || current == null) return previous == current;
        if (previous.Length != current.Length) return false;
        for (int index = 0; index < previous.Length; index++)
            if (!QuestSaveCodec.SameUnit(previous[index], current[index])) return false;
        return true;
    }

    private CharacterQuests? ChangedQuests(OnlinePlayer player, CharacterSnapshot current)
    {
        if (!storage.UsesDatabase || player.ActiveQuests is not { Count: > 0 }) return null;
        var merged = OnlineQuests.CurrentQuests(player, current);
        return merged.ValueEquals(current.Quests ?? CharacterQuests.Empty) ? null : merged;
    }

    private static SavedCursor CreateCursor(OnlinePlayer player, CharacterTiming? timing,
        SavedQuestUnit[]? activeQuests, double nextDue) =>
        new(player.SceneId, player.GzsIndex, FloatBits(player.Position.X), FloatBits(player.Position.Y),
            FloatBits(player.Position.Z), timing, activeQuests, nextDue);

    private double InitialCheckpointDue(ulong characterId, double time) =>
        time + (characterId % 100UL / 100.0) * Math.Max(0.04, CheckpointIntervalSeconds);

    private bool EnqueueIfDirty(OnlinePlayer player, double time, bool force = false)
    {
        var timing = storage.UsesDatabase ? BuildTiming(player, time) : null;
        var activeQuests = storage.UsesDatabase ? player.SnapshotActiveQuests() : null;
        savedCursors.TryGetValue(player.CharacterId, out var cursor);
        bool dirty = force || player.VitalsDirtyVersion > player.SavedVitalsVersion ||
            player.TimingDirtyVersion > player.SavedTimingVersion ||
            cursor == null || cursor.SceneId != player.SceneId || cursor.Line != player.GzsIndex ||
            cursor.XBits != FloatBits(player.Position.X) || cursor.YBits != FloatBits(player.Position.Y) ||
            cursor.ZBits != FloatBits(player.Position.Z) || !SameTiming(cursor.Timing, timing) ||
            !SameActiveQuests(cursor.ActiveQuests, activeQuests);
        double nextDue = time + Math.Max(0.04, CheckpointIntervalSeconds);
        if (!dirty)
        {
            savedCursors[player.CharacterId] = cursor! with { NextDueTime = nextDue };
            return false;
        }

        storage.EnqueueCheckpoint(player.AccountId, player.CharacterId, player.SceneId, player.GzsIndex,
            player.Position.X, player.Position.Y, player.Position.Z, timing, ToTick(time), activeQuests: activeQuests,
            vitals: player.VitalsDirtyVersion > player.SavedVitalsVersion ? player.CaptureVitals() : null);
        player.SavedVitalsVersion = player.VitalsDirtyVersion;
        player.SavedTimingVersion = player.TimingDirtyVersion;
        savedCursors[player.CharacterId] = CreateCursor(player, timing, activeQuests, nextDue);
        return true;
    }

    private void CompleteSynchronousCheckpoint(OnlinePlayer player, CharacterTiming? timing, double time)
    {
        storage.InvalidateCheckpoint(player.CharacterId);
        player.SavedVitalsVersion = player.VitalsDirtyVersion;
        player.SavedTimingVersion = player.TimingDirtyVersion;
        if (storage.UsesDatabase)
            savedCursors[player.CharacterId] = CreateCursor(player, timing, player.SnapshotActiveQuests(),
                time + Math.Max(0.04, CheckpointIntervalSeconds));
    }

    private void InvalidateCursor(OnlinePlayer player)
    {
        storage.InvalidateCheckpoint(player.CharacterId);
        savedCursors.Remove(player.CharacterId);
    }

    private void DrainFailedCheckpoints()
    {
        foreach (ulong failedId in storage.DrainFailedCheckpoints())
        {
            if (savedCursors.TryGetValue(failedId, out var failedCursor))
                savedCursors[failedId] = failedCursor with { SceneId = -1, NextDueTime = double.NegativeInfinity };
            if (!online.TryGetValue(failedId, out var player)) continue;
            if (player.VitalsDirtyVersion > 0)
                player.SavedVitalsVersion = Math.Min(player.SavedVitalsVersion, player.VitalsDirtyVersion - 1);
            if (player.TimingDirtyVersion > 0)
                player.SavedTimingVersion = Math.Min(player.SavedTimingVersion, player.TimingDirtyVersion - 1);
        }
    }

    internal void EnqueueAllOnlineCheckpoints(double time)
    {
        DrainFailedCheckpoints();
        foreach (var player in Players) EnqueueIfDirty(player, time);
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
            var recipients = output.Scene != 0 && output.Line is byte line ? PlayersInScene(output.Scene, line) :
                Players.Where(player => (output.Scene == 0 || player.SceneId == output.Scene) &&
                    (output.Line == null || player.GzsIndex == output.Line));
            foreach (var player in recipients)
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
        foreach (var players in playersByScene.Values) movement.Advance(players, time, sight, deliveries);
        List<OnlinePlayer>? approaches = null;
        foreach (var player in Players)
            if (player.SkillApproach != null) (approaches ??= []).Add(player);
        deliveries.AddRange(Combat.TickWorldCombat(Players, time, sight));
        if (itemUse != null)
            foreach (var player in Players)
                CompleteInventoryUse(player, time, deliveries);
        if (approaches != null)
            foreach (var player in approaches) movement.SyncSightForMove(player, Peers(player), sight, deliveries);
        foreach (var (player, due) in exitDeadlines.ToArray())
        {
            if (player.InFight && time < due) continue;
            try { deliveries.AddRange(FinishExit(player)); }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException)
            { Console.Error.WriteLine($"Exit failed for character {player.CharacterId}: {error.Message}"); }
        }
        if (storage.UsesDatabase)
        {
            DrainFailedCheckpoints();
            int enqueued = 0;
            int limit = Math.Max(1, MaxCheckpointsPerTick);
            foreach (var player in Players)
            {
                if (enqueued >= limit) break;
                if (savedCursors.TryGetValue(player.CharacterId, out var cursor) && time < cursor.NextDueTime)
                    continue;
                if (EnqueueIfDirty(player, time)) enqueued++;
            }
            if (time >= nextCheckpoint)
            {
                nextCheckpoint = time + Math.Max(0.04, CheckpointIntervalSeconds);
                storage.EnqueueClock(ToTick(time));
            }
        }
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Move(OnlinePlayer player, MovementIntent intent, double sight)
    {
        if (!Registered(player)) return [];
        var previous = player.Position;
        var deliveries = movement.HandleMove(player, intent, Peers(player), sight, now()).ToList();
        if (intent.StartsMovement && (player.Walk != null || player.Position != previous))
            InterruptInventoryUse(player, deliveries);
        Combat.SyncNpcSight(player, sight, deliveries);
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> Cast(OnlinePlayer player, CastIntent intent, double sight) =>
        Registered(player) && player.ItemUse == null ? Combat.HandleSkillCast(player, intent, Peers(player), sight) : [];

    public IReadOnlyList<WorldDelivery> UseInventorySkill(OnlinePlayer player, WorldSkillTaskCommand request, double sight) =>
        request.SkillId == ItemUseRuntime.PotionSkillId
            // 4A 02 carries the local actor as the skill target. Item-use
            // validation has no arbitrary target, so consume that wire field
            // after routing the request to the inventory slot.
            ? UseInventoryItem(player, request.Argument, 0, 0, sight)
            : Registered(player) && player.ItemUse == null
                ? Combat.HandleSkillTask(player, request, Peers(player), sight)
                : [];

    public IReadOnlyList<WorldDelivery> SelectTarget(OnlinePlayer player, ushort target, double sight) =>
        Registered(player) ? Combat.HandleTargetSelection(player, target, Peers(player), sight) : [];

    public IReadOnlyList<WorldDelivery> ChangeMoveMethod(OnlinePlayer player, byte method, double sight) =>
        Registered(player) ? movement.HandleMoveMethod(player, method, Peers(player), sight) : [];

    public IReadOnlyList<WorldDelivery> CancelState(OnlinePlayer player, ushort serial, double sight = 60) =>
        Registered(player) ? Combat.HandleCancelState(player, serial, Peers(player), sight) : [];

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
        Registered(player) ? Combat.AssignLoot(player, corpse, recipient, Peers(player)) : [];

    public IReadOnlyList<WorldDelivery> RollPartyLoot(OnlinePlayer player, ushort corpse) =>
        Registered(player) ? Combat.RollLoot(player, corpse, Peers(player)) : [];

    public IReadOnlyList<WorldDelivery> Revive(OnlinePlayer player, double sight)
    {
        if (!Registered(player)) return [];
        if (player.CombatHealth <= 0 && (player.VitalsDirtyVersion > 0 || player.TimingDirtyVersion > 0))
            ReadCheckpointBase(player);
        var deliveries = Combat.HandleReviveAtPortal(player).ToList();
        if (deliveries.Count == 0) return deliveries;
        UpdateSight(player, sight, deliveries);
        foreach (var viewer in Peers(player).Where(p => p != player &&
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
        movement.SyncSightForMove(player, Peers(player), sight, deliveries);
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
