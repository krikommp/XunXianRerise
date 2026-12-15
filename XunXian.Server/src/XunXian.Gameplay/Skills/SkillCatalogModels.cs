using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

public sealed class UnsupportedDirectHitException(string message) : InvalidOperationException(message);

public sealed class UnsupportedAreaEventException(string message) : InvalidOperationException(message);

public sealed record SkillMethod(
    int Key,
    string[] Row,
    string[][] Events,
    int TargetMask = 0x48,
    int TargetMode = 0,
    int? QueuedEnd = null,
    bool NpcPositioning = true,
    bool CarSource = false)
{
    public int Frames => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row[6]) ? "0" : Row[6]);

    public IReadOnlyList<string[]> Triggers(int kind)
    {
        string kindText = kind.ToString();
        var list = new List<string[]>();
        foreach (var ev in Events)
        {
            if (ev.Length > 2 && ev[2] == kindText) list.Add(ev);
        }
        return list;
    }

    public SkillMethod BindEntrySource()
    {
        var switches = Triggers(10012);
        if (switches.Count == 0) return this;
        if (switches.Count != 1) throw new InvalidOperationException($"unexpected entry source switch on method {Key}");
        var ev = switches[0];
        int mask = TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[4]) ? "0" : ev[4]);
        int mode = TableReader.ParseInt(string.IsNullOrWhiteSpace(ev[5]) ? "0" : ev[5]);
        return this with { TargetMask = mask, TargetMode = mode };
    }
}

public sealed record SkillTiming(int Frames, IReadOnlyList<int> ReleaseFrames, float StepSeconds = 0.04f)
{
    public CastTimes Start(double epoch)
    {
        var releases = new double[ReleaseFrames.Count];
        for (int i = 0; i < ReleaseFrames.Count; i++)
        {
            releases[i] = epoch + ReleaseFrames[i] * StepSeconds;
        }
        return new CastTimes(epoch, releases, epoch + Frames * StepSeconds);
    }
}

public sealed record CastTimes(double StartAt, IReadOnlyList<double> Releases, double ReadyAt);

public sealed record ContactAction(int SkillId, int Slot, SkillMethod Method, SkillTiming Timing, float RangeMetres);

public sealed record ProjectileAction(
    int SkillId,
    int Slot,
    SkillMethod Method,
    SkillTiming Timing,
    float SpeedPerStep,
    float RangeMetres,
    bool IsDelayedPointHit = false);

public sealed record AreaEvent(
    int EventId,
    int Phase,
    int Kind,
    int Frame,
    int Placement,
    float RadiusMetres,
    int HalfAngleDeg,
    int Limit,
    int RotationDeg,
    bool TerrainBypass);

public sealed record AreaAction(
    int SkillId,
    int Slot,
    SkillMethod Method,
    SkillTiming Timing,
    IReadOnlyList<AreaEvent> Events,
    bool BoundToMethod = true);

public sealed class AreaCast
{
    public AreaAction Action { get; }
    public CastTimes Times { get; }
    public int Cursor { get; set; }
    public object? Pending { get; set; }

    public AreaCast(AreaAction action, CastTimes times, int cursor = 0, object? pending = null)
    {
        Action = action;
        Times = times;
        Cursor = cursor;
        Pending = pending;
    }
}

public sealed record ProjectileStage(ProjectileAction Action, int OffsetFrames);

public sealed record SkillSequence(IReadOnlyList<ProjectileStage> Stages, double TotalSeconds);

public sealed class SequenceCast
{
    public SkillSequence Sequence { get; }
    public double Epoch { get; }
    public int Index { get; set; }

    public SequenceCast(SkillSequence sequence, double epoch)
    {
        Sequence = sequence;
        Epoch = epoch;
    }
}

public sealed record MethodJump(int FromSlot, int TriggerKind, int Chance, int TargetSlot, int TargetMethodKey);

public sealed record BranchStep(int Slot, SkillMethod Method, double DelaySeconds);

public sealed record BranchAction(int SkillId, IReadOnlyList<BranchStep> Steps, MethodJump? Jump);

public sealed class BranchCast
{
    public BranchAction Action { get; }
    public double Epoch { get; }
    public int Cursor { get; set; }

    public BranchCast(BranchAction action, double epoch)
    {
        Action = action;
        Epoch = epoch;
    }
}

public sealed record SkillDefinition(
    int Table,
    int Key,
    string[] Group,
    IReadOnlyList<SkillMethod> Methods)
{
    public int ResolveSlot(int? slot = null)
    {
        int resolved = slot ?? 0;
        if ((uint)resolved >= (uint)Methods.Count)
            throw new ArgumentOutOfRangeException(nameof(slot), $"skill {Key} has no method slot {resolved}");
        return resolved;
    }

    public int CooldownSeconds => TableReader.ParseInt(string.IsNullOrWhiteSpace(Group[20]) ? "0" : Group[20]);
    public float RangeYards => TableReader.ParseFloat(string.IsNullOrWhiteSpace(Group[21]) ? "0" : Group[21]);
}
