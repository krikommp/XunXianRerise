namespace Server;

public sealed record EventMainTables(ScheduleTable? ClientText, ScheduleTable? Areas,
    ScheduleTable? Registrations, ScheduleTable? Activities, IReadOnlyDictionary<int,string> Status)
{
    public sealed record InvalidKeys(int Count, string FirstMember, int FirstRecord);
    public IReadOnlyDictionary<int,InvalidKeys> Skipped { get; private init; } = new Dictionary<int,InvalidKeys>();

    public static EventMainTables Load(string root)
    {
        var catalog = ResourceCatalog.Read(root);
        var status = new Dictionary<int,string>();
        var skipped = new Dictionary<int,InvalidKeys>();
        ScheduleTable? Optional(int id, int key)
        {
            try
            {
                var reg = catalog.SingleRegistration(id);
                if (reg.KeyColumn != key) throw new InvalidDataException("unexpected key");
                var types = reg.TypeDeclaration.Split('*').Select(t => KeyIndex.Decimal(t) ?? throw new InvalidDataException()).ToArray();
                var rows = catalog.ReadScheduleRows(reg, (member, record) =>
                {
                    skipped[id] = skipped.TryGetValue(id, out var prior)
                        ? prior with { Count = prior.Count + 1 } : new(1, member, record);
                });
                status[id] = "loaded";
                return new(rows,key,types);
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException)
            {
                status[id] = ResourceCatalog.Failure(ex);
                return null;
            }
        }
        return new(Optional(28,0),Optional(121,1),Optional(149,0),Optional(415,1),status) { Skipped = skipped };
    }
}
