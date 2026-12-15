namespace Server;

public static class EventTableReader
{
    // Caller supplies the dynamic catalog's table id; numeric IDs are not globally unique.
    public static ScheduleTable Load(string root, int registeredId)
    {
        var catalog = ResourceCatalog.Read(root);
        return Load(catalog, catalog.SingleRegistration(registeredId));
    }

    internal static ScheduleTable Load(ResourceCatalog catalog, Registration registration, byte[]? snapshot = null)
    {
        var types = registration.TypeDeclaration.Split('*').Select(token =>
            KeyIndex.Decimal(token) is int code && code >= 0 ? code :
                throw new InvalidDataException("invalid event column type")).ToArray();
        if (registration.KeyColumn != 1 || registration.FirstRecord != 1 ||
            types is not [1, 0, 0, 0, 0, 4, 4, 4, 4, 0, ..] || (types.Length > 17 && types[17] != 0))
            throw new InvalidDataException("unsupported event table registration");

        var rows = catalog.ReadScheduleRows(registration, read: snapshot == null ? null : _ => snapshot);
        foreach (var row in rows)
        {
            bool InvalidNumber(int column) => row.Cells.ElementAtOrDefault(column) is { Length: > 0 } raw &&
                KeyIndex.Decimal(raw) == null;
            if (row.Cells.Count < 10 || InvalidNumber(2) || InvalidNumber(3) || InvalidNumber(17))
                throw new InvalidDataException($"invalid event row {row.Path}:{row.Line}");
        }
        return new(rows, registration.KeyColumn, types);
    }
}
