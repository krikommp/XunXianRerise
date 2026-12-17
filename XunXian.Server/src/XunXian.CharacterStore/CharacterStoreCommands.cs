using XunXian.Persistence;
using SaveDocument = Server.SaveDocument;

namespace XunXian.CharacterStore;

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
            using var store = new SqliteCharacterStore(target);
            var commit = store.Commit(new(id, account, 0, operation, save));
            Console.WriteLine($"character={id} revision={commit.Revision} replayed={commit.Replayed}");
            return 0;
        }
        if (args is ["export-v11", var source, var character, var destination] && ulong.TryParse(character, out var key))
        {
            using var store = OpenExisting(source);
            var snapshot = store.Read(key) ?? throw new InvalidDataException("character does not exist");
            var exported = SqliteCharacterStore.MaterializeV11(snapshot);
            using var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None);
            output.Write(exported);
            output.Flush(flushToDisk: true);
            Console.WriteLine($"character={key} revision={snapshot.Revision}");
            return 0;
        }
        if (args is ["backup", var db, var backup])
        {
            using var store = OpenExisting(db);
            store.BackupTo(backup);
            Console.WriteLine("SQLite backup complete");
            return 0;
        }
        throw new ArgumentException("character-store import-v11 <database> <save> <operation-guid> | export-v11 <database> <character-id> <save> | backup <database> <destination>");
    }

    private static SqliteCharacterStore OpenExisting(string path) =>
        File.Exists(path) ? new(path) : throw new FileNotFoundException("character database does not exist", path);
}
