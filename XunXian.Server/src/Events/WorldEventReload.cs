namespace Server;

public sealed record EventReloadResult(string State, long? CandidateMtime, long ObservedMtime,
    bool ReloadRequested, long ActiveMtime, string? Reason = null);

public sealed class WorldEventReload
{
    private readonly ResourceCatalog catalog;
    private readonly Registration registration;
    public ScheduleTable Active { get; private set; }
    public ScheduleTable? Previous { get; private set; }
    public long? PreviousMtime { get; private set; }
    public long Mtime { get; private set; }
    public long ObservedMtime { get; private set; }

    public WorldEventReload(string root)
    {
        catalog = ResourceCatalog.Read(root);
        registration = catalog.SingleRegistration(3);
        if (registration.Members is not ["world_event.txt"])
            throw new InvalidDataException("Expected one world_event.txt member for dynamic table 3");
        var source = new FileInfo(ResourceCatalog.MemberPath(Path.GetFullPath(root), registration.Members[0]));
        Active = Snapshot(source);
        Mtime = ObservedMtime = Seconds(source);
    }

    private static long Seconds(FileInfo file) => new DateTimeOffset(file.LastWriteTimeUtc).ToUnixTimeSeconds();

    private ScheduleTable Snapshot(FileInfo file)
    {
        var stamp = file.LastWriteTimeUtc;
        long size = file.Length;
        using var input = file.Open(FileMode.Open, FileAccess.Read, FileShare.Read);
        if (size != input.Length || size > Array.MaxLength || File.GetLastWriteTimeUtc(input.SafeFileHandle) != stamp)
            throw new IOException("Candidate changed before reading or exceeds supported size");
        byte[] data = new byte[size];
        input.ReadExactly(data);
        file.Refresh();
        if (input.Length != size || file.Length != size || file.LastWriteTimeUtc != stamp ||
            File.GetLastWriteTimeUtc(input.SafeFileHandle) != stamp)
            throw new IOException("Candidate changed during reading");
        return EventTableReader.Load(catalog, registration, data);
    }

    public SchedulePlan Plan(DateTime at, IEnumerable<int>? ids = null) => WorldEventSchedule.Plan(Active, Previous, at, ids);

    public EventReloadResult Check(string path)
    {
        long? sample = null;
        bool requested = false;
        EventReloadResult Result(string state, string? reason = null) => new(state, sample, ObservedMtime, requested, Mtime, reason);
        try
        {
            var file = new FileInfo(path);
            var attributes = file.Attributes;
            if ((int)attributes == -1) return Result("missing");
            if ((attributes & (FileAttributes.Directory | FileAttributes.Device)) != 0) return Result("rejected", "not_regular_file");
            sample = Seconds(file);
            if (sample is <= 0 or > int.MaxValue) return Result("invalid_mtime");
            if (sample == ObservedMtime) return Result("unchanged");
            // Python consumes the observed second even when decoding the revision fails.
            ObservedMtime = sample.Value;
            requested = true;
            var replacement = Snapshot(file);
            (Previous, PreviousMtime) = (Active, Mtime);
            (Active, Mtime) = (replacement, sample.Value);
            return Result("replaced");
        }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException)
        {
            return requested ? Result("rejected", "missing_after_stat") : Result("missing");
        }
        catch (Exception e) when (e is IOException or InvalidDataException or UnauthorizedAccessException or ArgumentException)
        {
            return Result("rejected", e.Message);
        }
    }
}
