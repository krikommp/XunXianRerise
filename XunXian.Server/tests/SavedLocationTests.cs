namespace Server;

public static class SavedLocationTests
{
    [Test]
    public static void RelocationPreservesHistoryAndAppendsClearedAndMissingFields()
    {
        // Python player_save_codec.py vector. The name payload contains a fake scene record.
        const string original = "000b000b000101000000803f011c00aaaa010200000000400202000101000000404001070014011c00aaaaff";
        const string expected = "000b000b000101000000803f011c00341201020000000040020200010100000020c001070014011c00aaaa0102000000000001030000000080012400ffff";
        byte[] blob = Convert.FromHexString(original);
        byte[] moved = SavedLocation.RelocatePlayerSave(blob, 0x1234, 255, [-2.5f, 0, -0f]);
        Check.Equal(expected, Convert.ToHexStringLower(moved));
        Check.Equal(original, Convert.ToHexStringLower(blob));
        Check.True(moved.SequenceEqual(SavedLocation.RelocatePlayerSave(moved, 0x1234, 255, [-2.5f, 0, -0f])));
    }

    [Test]
    public static void DeadAreaZeroOnlyWritesAnEffectiveScalar()
    {
        byte[] blob = Convert.FromHexString("000b000b00011e00abcd011e00ffffff");
        Check.Equal("000b000b00011e00abcd011e000000ff", Convert.ToHexStringLower(SavedLocation.SetDeadArea(blob, 0)));
        const string cleared = "000b000b00011e00abcd011e00ffff021e00ff";
        blob = Convert.FromHexString(cleared);
        Check.Equal(cleared, Convert.ToHexStringLower(SavedLocation.SetDeadArea(blob, 0)));
        Check.Equal("000b000b00011e00abcd011e00ffff021e00011e003412ff",
            Convert.ToHexStringLower(SavedLocation.SetDeadArea(blob, 0x1234)));
    }

    [Test]
    public static void LocationRejectsInvalidInputs()
    {
        static void Reject(string error, Action action)
        {
            try { action(); }
            catch (ArgumentException ex) when (ex.Message == error) { return; }
            throw new Exception($"Expected {error}");
        }
        byte[] blob = Convert.FromHexString("000b000b00ff");
        Reject("INVALID_DEAD_AREA", () => SavedLocation.SetDeadArea(blob, -1));
        Reject("INVALID_DEAD_AREA", () => SavedLocation.SetDeadArea(blob, 65536));
        Reject("INVALID_UINT16", () => SavedLocation.RelocatePlayerSave(blob, 65536, 1, [0, 0, 0]));
        Reject("INVALID_UINT8", () => SavedLocation.RelocatePlayerSave(blob, 1, 256, [0, 0, 0]));
        Reject("INVALID_POSITION_XYZ", () => SavedLocation.RelocatePlayerSave(blob, 0, 0, [1, 2]));
        Reject("NONFINITE_POSITION", () => SavedLocation.RelocatePlayerSave(blob, 0, 0, [0, float.NaN, 1]));
    }
}
