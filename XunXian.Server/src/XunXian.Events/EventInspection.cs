using System.Globalization;
using System.Text.Json;

namespace Server;

public static class EventInspection
{
    public static int Run(string catalog, string time, TextWriter output, string? mainRoot = null)
    {
        if (!DateTime.TryParseExact(time, "yyyy-MM-dd'T'HH:mm:ss", CultureInfo.InvariantCulture,
            DateTimeStyles.None, out var at))
            throw new ArgumentException("inspect events <dynamic-root> <yyyy-MM-ddTHH:mm:ss> [main-root]");
        var table = EventTableReader.Load(catalog, 3);
        var plan = WorldEventSchedule.Plan(table, null, at);
        if (plan.Status != "loaded") throw new InvalidDataException(plan.Status);
        var runtime = new WorldEventRuntime().Initialize(table, at);
        var main = mainRoot == null ? null : EventMainTables.Load(mainRoot);
        var state = WorldEventState.Report(table, at, registrations: main?.Registrations, activities: main?.Activities);
        var notices = WorldEventNotices.Index(table, areas: main?.Areas, clientText: main?.ClientText);
        output.WriteLine(JsonSerializer.Serialize(new { plan, runtime, state, notices, mainTables = main?.Status, skippedKeys = main?.Skipped }));
        return 0;
    }
}
