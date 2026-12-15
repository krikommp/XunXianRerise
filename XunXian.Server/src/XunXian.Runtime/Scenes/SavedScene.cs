using System.Globalization;

namespace Server;

public sealed record SceneTemplate(ushort SceneId, byte Host, ushort VisibilityRadius);
public sealed class SceneMember
{
    internal SceneMember(ulong id, ulong generation, SavedScene owner) => (Id, Generation, Owner) = (id, generation, owner);
    public ulong Id { get; }
    public ulong Generation { get; }
    internal SavedScene Owner { get; }
    internal long? RecoverySecond { get; set; }
    internal RageClock Rage { get; } = new();
    internal StateSlots Slots { get; } = new();
    internal SkillCooldowns Cooldowns { get; } = new();
}

// Single-owner scene. The world journal is authoritative for movement, never a second mutable save.
public sealed partial class SavedScene : IDisposable
{
    private readonly World world;
    private readonly string directory;
    private bool disposed;
    public SceneTemplate Template { get; }
    public SceneRefreshObjects Refresh { get; } = new();

    public SavedScene(string root, SceneTemplate template, uint instance)
    {
        Template = template;
        directory = Directory.CreateDirectory(Path.Combine(root,
            FormattableString.Invariant($"{template.SceneId}-{template.Host}-{instance}"))).FullName;
        world = new World(Path.Combine(directory, "world.log"), template.VisibilityRadius, id => File.ReadAllBytes(Seed(id)));
    }

    private string Seed(ulong id) => Path.Combine(directory, id.ToString(CultureInfo.InvariantCulture) + ".v11");

    public bool HasSeed(ulong id) => File.Exists(Seed(id));

    // Publish the immutable seed first. A crash before create-positioned can be retried on Enter.
    public void Import(byte[] blob)
    {
        ObjectDisposedException.ThrowIf(disposed, this);
        var save = SaveDocument.Parse(blob);
        var (id, _, _) = Validate(save);
        var temp = Path.Combine(directory, Guid.NewGuid().ToString("N"));
        try
        {
            using (var file = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                file.Write(blob);
                file.Flush(true);
            }
            File.Move(temp, Seed(id));
        }
        finally { File.Delete(temp); }
    }

    private (ulong Id, ulong Account, float[] Position) Validate(SaveDocument save)
    {
        if (save.Scalar(4) is not ulong id || save.Scalar(5) is not ulong account ||
            save.Scalar(28) is not ushort scene || scene != Template.SceneId ||
            save.Scalar(36) is not byte host || host != Template.Host ||
            save.Scalar(1) is not float x || save.Scalar(2) is not float y || save.Scalar(3) is not float z)
            throw new InvalidDataException("Invalid scene seed");
        return (id, account, [x, y, z]);
    }

    public SceneMember Enter(ulong id, ulong account)
    {
        ObjectDisposedException.ThrowIf(disposed, this);
        var (character, owner, p) = Validate(SaveDocument.Parse(File.ReadAllBytes(Seed(id))));
        if (id != character || account != owner) throw new InvalidOperationException("world:WrongAccount");
        return new(id, world.EnterSaved(id, account, p), this);
    }

    private void Check(SceneMember member)
    {
        ObjectDisposedException.ThrowIf(disposed, this);
        if (member.Owner != this || !world.Active(member.Id, member.Generation))
            throw new InvalidOperationException("world:StaleSession");
    }

    public string Move(SceneMember member, ulong revision, ulong operation, float x, float y, float z)
    {
        Check(member);
        return world.Execute(FormattableString.Invariant($"move3 {member.Id} {member.Generation} {revision} {operation} {x:R} {y:R} {z:R}"));
    }

    public string MoveItem(SceneMember member, ulong revision, ulong operation, ushort source, ushort destination, int quantity, int stackLimit)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"item {source} {destination} {quantity} {stackLimit}");
    }

    public string SetQuestStatus(SceneMember member, ulong revision, ulong operation, int quest, int status)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"quest {quest} {status}");
    }

    public ulong Revision(SceneMember member)
    {
        Check(member);
        return world.SavedRevision(member.Id, member.Generation);
    }

    public ulong[] Nearby(SceneMember member)
    {
        Check(member);
        return world.NearbyIds(member.Id, member.Generation);
    }

    public byte[] Snapshot(SceneMember member)
    {
        Check(member);
        return world.ProjectSavedLocation(member.Id, member.Generation, File.ReadAllBytes(Seed(member.Id)), Template);
    }

    public void Leave(SceneMember member)
    {
        Check(member);
        world.Execute($"leave {member.Id} {member.Generation}");
    }

    public void Dispose()
    {
        disposed = true;
        world.Dispose();
    }
}
