namespace Server;

public sealed record ScheduleRow(int EventId, string Path, int Line, IReadOnlyList<string> Cells);
