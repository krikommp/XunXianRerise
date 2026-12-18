using XunXian.Core;
using System.Text;
using XunXian.Persistence;
using XunXian.Gameplay.Skills;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace Server;

public class OnlinePlayer
{
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936)
        ?? CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    public string CharacterName { get; set; } = "";
    public bool UsesNativeWorldFeatures { get; set; } = true;
    private OnlineCombat.OnlineCast? onlineCast;
    private OnlineCombat.SkillApproach? skillApproach;
    internal OnlineCombat.OnlineCast? OnlineCast
    {
        get => onlineCast;
        set { onlineCast?.Selection.Dispose(); onlineCast = value; }
    }
    internal OnlineCombat.SkillApproach? SkillApproach
    {
        get => skillApproach;
        set { skillApproach?.Selection.Dispose(); skillApproach = value; }
    }
    internal List<OnlineCombat.ProjectileImpact> SkillProjectiles { get; } = [];
    internal (PendingItemUse Item, double Due)? ItemUse { get; set; }
    internal uint ItemUseSeed { get; set; }
    internal Dictionary<ushort, OnlineCombat.PeriodicRage> SkillRageStates { get; } = [];
    internal void ClearSkillProjectiles()
    {
        foreach (var projectile in SkillProjectiles) projectile.Selection.Dispose();
        SkillProjectiles.Clear();
    }
    public byte MoveMethod { get; set; } = 1;
    public bool InFight { get; set; }
    public int? RecoverySecond { get; set; }
    internal HashSet<int> KnownNpcs { get; } = [];
    internal Dictionary<ushort, byte>? QuestFlags { get; set; }
    internal Dictionary<ushort, SavedQuestUnit>? ActiveQuests { get; set; }

    internal CharacterQuests? SnapshotQuests()
    {
        if (QuestFlags == null && ActiveQuests == null) return null;
        var flags = QuestFlags == null ? new Dictionary<ushort, byte>() : new Dictionary<ushort, byte>(QuestFlags);
        var active = ActiveQuests == null ? new Dictionary<ushort, SavedQuestUnit>() :
            ActiveQuests.ToDictionary(p => p.Key, p => QuestSaveCodec.CloneUnit(p.Value));
        return new(flags, active);
    }

    internal SavedQuestUnit[]? SnapshotActiveQuests() =>
        ActiveQuests == null ? null : ActiveQuests.Values.OrderBy(u => u.QuestId).Select(QuestSaveCodec.CloneUnit).ToArray();

    internal void LoadQuests(CharacterQuests? quests)
    {
        if (quests == null) { QuestFlags = null; ActiveQuests = null; return; }
        QuestFlags = new Dictionary<ushort, byte>(quests.Flags);
        ActiveQuests = quests.Active.ToDictionary(p => p.Key, p => QuestSaveCodec.CloneUnit(p.Value));
    }

    public IReadOnlySet<int> VisibleNpcs => KnownNpcs;
    public RageClock RageClock { get; set; } = new();
    public (int Model, int Level, int Career) Appearance { get; set; }
    public ushort[] VisibleEquipment { get; set; } = new ushort[8];

    public int CombatHealth { get; set; }
    public int MaxHealth { get; set; }
    public int CombatMana { get; set; }
    public int MaxMana { get; set; }
    public int CombatRage { get; set; }
    public int CombatStamina { get; set; }
    public int Stamina { get => CombatStamina; set => CombatStamina = value; }
    public Dictionary<ushort, (int Remaining, long ExpiresAtMs)> CombatShields { get; } = [];
    public long VitalsDirtyVersion { get; private set; }
    public long TimingDirtyVersion { get; private set; }
    internal long SavedVitalsVersion { get; set; }
    internal long SavedTimingVersion { get; set; }
    public void MarkVitalsDirty() => VitalsDirtyVersion++;
    public void MarkTimingDirty() => TimingDirtyVersion++;
    public CombatVitalsCheckpoint CaptureVitals() => new(CombatHealth, CombatMana, CombatRage, CombatStamina);
    public ICareerState CareerState { get; } = new CareerStateBag();
    public int MaxStamina { get; set; }
    public ushort DeadAreaId { get; set; }
    public long LastCombatMs { get; set; } = -2000;
    public ushort OpenLootTargetId { get; set; }
    public Dictionary<ushort, (ushort Group, double ExpiresAt)> ActiveStates { get; } = [];

    public ulong AccountId { get; set; }
    public ulong CharacterId { get; set; }
    public long SessionEpoch { get; internal set; }
    public long Generation { get; internal set; }
    public int SceneId { get; set; }
    public int GzsIndex { get; set; }
    public int AutoId { get; set; }
    public bool InWorld { get; set; }
    public Vec3F Position { get; set; }
    public ulong AreaId { get; set; }
    public SceneNavigation? Navigation { get; set; }
    public ushort Yaw { get; set; }
    public SavedScene? ActiveScene { get; private set; }
    public SceneMember? SceneMember { get; private set; }

    public GroundMotion? Walk { get; private set; }
    public ulong DestinationArea { get; private set; }

    public bool BeginWalk(Vec3F requested, float speed, double now)
    {
        if (Navigation == null || !float.IsFinite(speed) || speed <= 0) return false;
        var origin = Navigation.ResolveEntry(new RefreshMarker("walk", Position.X, Position.Y, Position.Z, "0"));
        if (origin == null || Navigation.Resolver.GroundSegment(origin, new(requested.X, requested.Z)) is not {} end)
            return false;
        var destination = WorldMaps.Position(end);
        if (Vec3F.DistanceXZ(Position, destination) > 0)
            Yaw = (ushort)SkillMotionMath.WorldHeading(Position, destination);
        DestinationArea = end.NavigationId;
        Walk = new(Position, destination, speed, GroundMotion.UpdateCount(now, AutoId));
        return true;
    }

    public bool AdvanceWalk(double now)
    {
        if (Walk?.Advance(now, AutoId) is not {} point) return false;
        if (Navigation?.ResolveEntry(new RefreshMarker("walk", point.X, point.Y, point.Z, "0")) is {} placement)
        {
            MoveTo(WorldMaps.Position(placement), placement.NavigationId);
            if (point != Walk.Destination) return true;
        }
        Walk = null;
        return true;
    }

    public void StopWalk() => Walk = null;

    public bool SharesScene(OnlinePlayer other) => SceneId == other.SceneId && GzsIndex == other.GzsIndex;

    public void Join(SavedScene? scene, byte[] save)
    {
        if (scene == null) return;
        if (!scene.HasSeed(CharacterId)) scene.Import(save);
        var member = scene.Enter(CharacterId, AccountId);
        try
        {
            var point = scene.PositionForCast(member);
            if ((float)point.X != Position.X || (float)point.Y != Position.Y || (float)point.Z != Position.Z)
                Commit(scene, member, Position);
        }
        catch
        {
            scene.Leave(member);
            throw;
        }
        ActiveScene = scene;
        SceneMember = member;
    }

    public void Transfer(SavedScene? destination, ushort sceneId, Vec3F point, byte[] current, Action<byte[]> persist,
        byte? targetLine = null)
    {
        var next = new OnlinePlayer
        {
            SceneId = sceneId, GzsIndex = targetLine ?? GzsIndex, CharacterId = CharacterId, AccountId = AccountId, Position = point
        };
        var blob = next.LocatedSave(current);
        if (destination != ActiveScene)
            next.Join(destination, blob);
        else if (destination != null && SceneMember != null)
            Commit(destination, SceneMember, point);
        try { persist(blob); }
        catch
        {
            next.Detach();
            if (destination != null && destination == ActiveScene && SceneMember != null)
                Commit(destination, SceneMember, Position);
            throw;
        }
        if (destination != ActiveScene)
        {
            Detach();
            ActiveScene = next.ActiveScene;
            SceneMember = next.SceneMember;
        }
        StopWalk();
        Position = point;
        SceneId = sceneId;
        GzsIndex = next.GzsIndex;
    }

    public int TakeDamage(int damage, ushort area, byte[] save, Action<byte[]> persist)
    {
        if (CombatHealth <= 0 || damage <= 0) return 0;
        int lost = Math.Min(CombatHealth, damage);
        int remaining = CombatHealth - lost;
        var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int>
        {
            [PlayerAttributeIds.Health] = remaining
        });
        if (remaining == 0) updated = SavedPlayerState.SetDeathArea(updated, area);
        persist(LocatedSave(updated));
        CombatHealth = remaining;
        LastCombatMs = Environment.TickCount64;
        if (remaining == 0)
        {
            DeadAreaId = area;
            StopWalk();
        }
        return lost;
    }

    public bool Revive(Vec3F portal, ulong navigation, byte[] save, Action<byte[]> persist)
    {
        if (CombatHealth > 0 || navigation == 0) return false;
        int health = Math.Max(1, MaxHealth / 5);
        int mana = MaxMana / 5;
        int stamina = Math.Max(1, MaxStamina / 5);
        var attributes = new Dictionary<int, int>
        {
            [PlayerAttributeIds.Health] = health,
            [PlayerAttributeIds.Mana] = mana,
            [PlayerAttributeIds.CurrentStamina] = stamina,
            [34] = 1,
        };
        if (VitalsDirtyVersion > SavedVitalsVersion) attributes[PlayerAttributeIds.Rage] = CombatRage;
        var updated = SavedPlayerState.UpdateAttributes(save, attributes);
        Transfer(ActiveScene, checked((ushort)SceneId), portal, SavedPlayerState.SetDeathArea(updated, 0), persist);
        AreaId = navigation;
        CombatHealth = health;
        CombatMana = mana;
        Stamina = stamina;
        DeadAreaId = 0;
        LastCombatMs = Environment.TickCount64;
        return true;
    }

    internal void ResetWorldState()
    {
        Detach();
        AutoId = 0;
        InWorld = false;
        Navigation = null;
        RageClock = new();
        InFight = false;
        RecoverySecond = null;
        ResetTransientCombatState();
        SkillRageStates.Clear();
        ActiveStates.Clear();
        CombatShields.Clear();
        ((CareerStateBag)CareerState).Clear();
        SavedVitalsVersion = VitalsDirtyVersion;
        SavedTimingVersion = TimingDirtyVersion;
    }

    internal void ResetTransientCombatState()
    {
        Yaw = 0;
        OnlineCast = null;
        SkillApproach = null;
        ItemUse = null;
        ItemUseSeed = 0;
        ClearSkillProjectiles();
    }

    public void Detach()
    {
        StopWalk();
        if (SceneMember != null) ActiveScene!.Leave(SceneMember);
        SceneMember = null;
        ActiveScene = null;
    }

    private static void Commit(SavedScene scene, SceneMember member, Vec3F point)
    {
        var revision = scene.Revision(member);
        var result = scene.Move(member, revision, checked(revision + 1), point.X, point.Y, point.Z);
        if (!result.StartsWith("OK ", StringComparison.Ordinal)) throw new InvalidOperationException(result);
    }

    public void MoveTo(Vec3F point, ulong navigation)
    {
        if (SceneMember != null) Commit(ActiveScene!, SceneMember, point);
        if (Position.X != point.X || Position.Z != point.Z)
            Yaw = (ushort)SkillMotionMath.WorldHeading(Position, point);
        Position = point;
        if (navigation != 0) AreaId = navigation;
    }

    public byte[] LocatedSave(byte[] current) => SavedLocation.RelocatePlayerSave(current,
        SceneId, GzsIndex, [Position.X, Position.Y, Position.Z]);

    public void Restore(byte[] blob, Func<int, int, IReadOnlyList<string>?>? tableRowLookup)
    {
        var doc = SaveDocument.Parse(blob);
        var attrs = PlayerAttributes.Read(doc);
        if (doc.Scalar(7) is byte[] nameBytes && nameBytes.Length > 0) CharacterName = Gbk.GetString(nameBytes);
        var location = SavedLocation.Read(doc);
        if (location.Scene is ushort sid && sid > 0) SceneId = sid;
        if (location.Line is byte gzs && gzs > 0) GzsIndex = gzs;
        Position = new Vec3F(location.X ?? Position.X, location.Y ?? Position.Y, location.Z ?? Position.Z);

        int model = attrs.GetValueOrDefault(PlayerAttributeIds.Model, Appearance.Model);
        int level = attrs.GetValueOrDefault(PlayerAttributeIds.Level, Appearance.Level);
        int career = attrs.GetValueOrDefault(PlayerAttributeIds.Career, Appearance.Career);
        Appearance = (model, level, career);
        if (attrs.TryGetValue(PlayerAttributeIds.Health, out int hp))
        {
            CombatHealth = hp;
            if (hp > 0) MaxHealth = Math.Max(MaxHealth, hp);
        }
        if (attrs.TryGetValue(PlayerAttributeIds.Mana, out int mp))
        {
            CombatMana = mp;
            if (mp > 0) MaxMana = Math.Max(MaxMana, mp);
        }
        CombatRage = attrs.GetValueOrDefault(PlayerAttributeIds.Rage);
        CombatStamina = attrs.GetValueOrDefault(PlayerAttributeIds.CurrentStamina);
        if (CombatStamina > 0) MaxStamina = Math.Max(MaxStamina, CombatStamina);
        DeadAreaId = doc.Scalar(30) is ushort deadArea ? deadArea : (ushort)0;
        if (tableRowLookup != null)
        {
            if (attrs.ContainsKey(4) && attrs.ContainsKey(5) && attrs.ContainsKey(6))
                (MaxHealth, MaxMana, MaxStamina) =
                    VitalLimits.ForPortal(attrs, EquipmentRuntime.FlatEquipmentAttributes(tableRowLookup, blob));
            VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(tableRowLookup, blob, model & 0xffff);
        }
    }
}
