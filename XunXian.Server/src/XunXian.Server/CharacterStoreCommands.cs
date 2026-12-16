using XunXian.Persistence;

namespace Server;

internal static class CharacterStoreCommands
{
    public static int Run(string[] args)
    {
        if (args is ["import-v11", var target, var file, var receipt] && Guid.TryParse(receipt, out var operation))
        {
            byte[] save = File.ReadAllBytes(file);
            var document = SaveDocument.Parse(save);
            if (document.Scalar(4) is not ulong id || document.Scalar(5) is not ulong account)
                throw new InvalidDataException("missing v11 identity");
            var commit = new SqliteCharacterStore(target).Commit(new(id, account, 0, operation, save));
            Console.WriteLine($"character={id} revision={commit.Revision} replayed={commit.Replayed}");
            return 0;
        }
        if (args is ["export-v11", var source, var character, var destination] && ulong.TryParse(character, out var key))
        {
            var snapshot = OpenExisting(source).Read(key) ?? throw new InvalidDataException("character does not exist");
            using var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            output.Write(snapshot.Save);
            output.Flush(flushToDisk: true);
            Console.WriteLine($"character={key} revision={snapshot.Revision}");
            return 0;
        }
        if (args is ["backup", var db, var backup])
        {
            OpenExisting(db).BackupTo(backup);
            Console.WriteLine("SQLite backup complete");
            return 0;
        }
        throw new ArgumentException("character-store import-v11 <database> <save> <operation-guid> | export-v11 <database> <character-id> <save> | backup <database> <destination>");
    }

    private static SqliteCharacterStore OpenExisting(string path) =>
        File.Exists(path) ? new(path) : throw new FileNotFoundException("character database does not exist", path);

    public static async Task BackupPeriodically(string database, string destination, TimeSpan interval, CancellationToken stop)
    {
        var store = OpenExisting(database);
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
