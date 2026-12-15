namespace Server;

static class LegacyTests
{
    // Independent little-endian 7Q + zlib CRC32 vector: create, enter, quest, accept, turn-in, fee, move.
    private const string Legacy = "WFg4MExPRzEEAAAAAAAAAAEAAAAAAAAACgAAAAAAAAAAAAAAAAAAAAcACABkADwASwAMAGUABQBmAGcAAgAZAJNZ/NsCAAAAAAAAAAEAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAHz8F3oJAAAAAAAAAAoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAHgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAHPWBBoMAAAAAAAAAAEAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAACgAAAAAAAAABAAAAAAAAAKPV/WIOAAAAAAAAAAEAAAAAAAAAAQAAAAAAAAABAAAAAAAAAAIAAAAAAAAACgAAAAAAAAACAAAAAAAAAGxZnH4gAAAAAAAAAAEAAAAAAAAAAQAAAAAAAAACAAAAAAAAAAEAAAAAAAAAJQAAAAAAAAADAAAAAAAAAApkdB8DAAAAAAAAAAEAAAAAAAAAAQAAAAAAAAADAAAAAAAAAAMAAAAAAAAA+P///wwAAAAEAAAAAAAAAJhBfpk=";

    [Test]
    public static void ImportRetainsFeeAndReceipt()
    {
        var source = Path.GetTempFileName();
        var target = source + ".journal";
        try
        {
            File.WriteAllBytes(source, Convert.FromBase64String(Legacy));
            Check.Equal(7, World.ImportLegacy(source, target));
            Check.Equal(Legacy, Convert.ToBase64String(File.ReadAllBytes(source)));
            using var world = new World(target);
            Check.Equal("OK 2", world.Execute("enter 1 10 1"));
            Check.Equal("OK 4 12 -8", world.Execute("move 1 2 3 3 12 -8"));
            Check.Equal("OK 4 12 -8 1 60 75 17 0 83 100 75", world.Execute("role 1 2"));
        }
        finally { File.Delete(source); File.Delete(target); }
    }

    [Test]
    public static void CorruptImportPublishesNothing()
    {
        var source = Path.GetTempFileName();
        var target = source + ".journal";
        try
        {
            byte[] bytes = Convert.FromBase64String(Legacy);
            bytes[^1] ^= 1;
            File.WriteAllBytes(source, bytes);
            try { World.ImportLegacy(source, target); throw new Exception("Accepted bad CRC"); }
            catch (InvalidDataException) { Check.True(!File.Exists(target)); }
        }
        finally { File.Delete(source); File.Delete(target); }
    }
}
