namespace Server;

public sealed record ScheduleCalendar(string Kind, object? Start = null, object? End = null, int? Weekday = null);
public sealed record ScheduleEvaluation(ScheduleCalendar Calendar, bool DateMatches, DateTime Start,
    DateTime End, bool TimeMatches)
{
    public bool InsideSchedule => DateMatches && TimeMatches;
}

public static partial class WorldEventSchedule
{
    private static DateOnly CalendarDate(int period, DateTime today, int[] parts)
    {
        int year = period == 4 ? parts.ElementAtOrDefault(0) : today.Year;
        int month = period == 1 ? today.Month : parts.ElementAtOrDefault(period == 4 ? 1 : 0);
        int day = parts.ElementAtOrDefault(period switch { 1 => 0, 0 => 1, _ => 2 });
        // The original constructor accepts days through 31 and carries into the next month.
        if (day is < 1 or > 31) throw new ArgumentOutOfRangeException(nameof(day));
        return new DateOnly(year, month, 1).AddDays(day - 1);
    }

    private static (bool Matches, ScheduleCalendar Calendar) CalendarMatch(int period, DateTime today,
        int[] start, int[] end)
    {
        if (period == 3) return (true, new("daily"));
        if (period == 2)
        {
            int low = start.ElementAtOrDefault(0), high = end.ElementAtOrDefault(0);
            int weekday = today.DayOfWeek == DayOfWeek.Sunday ? 7 : (int)today.DayOfWeek;
            return (low != 0 && high != 0 && low <= weekday && weekday <= high,
                new("weekday_range", low, high, weekday));
        }
        var first = CalendarDate(period, today, start);
        var last = CalendarDate(period, today, end);
        var date = DateOnly.FromDateTime(today);
        return (first <= date && date <= last, new("date_range", first, last));
    }

    private static ScheduleEvaluation Evaluate(int period, IReadOnlyDictionary<string, ScheduleField> fields, DateTime at)
    {
        int[] Parts(string name) => (int[])fields[name].Value!;
        DateTime LocalTime(int[] parts) => at.Date.AddMinutes(
            parts.ElementAtOrDefault(0) * 60L + parts.ElementAtOrDefault(1));

        var (matches, calendar) = CalendarMatch(period, at.Date, Parts("date_start"), Parts("date_end"));
        var start = LocalTime(Parts("time_start"));
        var end = LocalTime(Parts("time_end"));
        return new(calendar, matches, start, end, start <= at && at < end);
    }
}
