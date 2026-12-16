using XunXian.Gameplay.Skills;

namespace Server;

public class OnlinePlayer
{
    public ulong AccountId { get; set; }
    public ulong CharacterId { get; set; }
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

    public void Transfer(SavedScene? destination, ushort sceneId, Vec3F point, byte[] current, Action<byte[]> persist)
    {
        var next = new OnlinePlayer
        {
            SceneId = sceneId, GzsIndex = GzsIndex, CharacterId = CharacterId, AccountId = AccountId, Position = point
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
        Position = point;
        SceneId = sceneId;
    }

    public void Detach()
    {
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
}
