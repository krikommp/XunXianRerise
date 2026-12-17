using XunXian.Persistence;

namespace Server;

internal static class CharacterStoreBackup
{
    public static async Task BackupPeriodically(string database, string destination, TimeSpan interval, CancellationToken stop)
    {
        if (!File.Exists(database)) throw new FileNotFoundException("character database does not exist", database);
        using var store = new SqliteCharacterStore(database);
        var output = Directory.CreateDirectory(destination);
        using var timer = new PeriodicTimer(interval);
        while (await timer.WaitForNextTickAsync(stop))
        {
            string file = Path.Combine(output.FullName, FormattableString.Invariant($"characters-{DateTimeOffset.UtcNow:yyyyMMdd-HHmmss-fff}.sqlite"));
            try { store.BackupTo(file); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException)
            { Console.Error.WriteLine($"Character database backup failed: {error.Message}"); }
        }
    }
}
