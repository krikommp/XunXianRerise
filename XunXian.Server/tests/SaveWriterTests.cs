namespace Server;

static class SaveWriterTests
{
    static void Reject<T>(Action action) where T : Exception
    {
        try { action(); }
        catch (T) { return; }
        throw new Exception($"Expected {typeof(T).Name}");
    }

    [Test]
    static void VarUIntWidthBoundaries()
    {
        foreach (var (value, hex) in new[]
        {
            (0, "00"), (63, "FC"), (64, "0101"), (16383, "FDFF"),
            (16384, "020001"), (4194303, "FEFFFF"), (4194304, "03000001"), (1073741823, "FFFFFFFF")
        }) Check.Equal(hex, Convert.ToHexString(SaveWriter.VarUInt(value)));
        Reject<ArgumentOutOfRangeException>(() => SaveWriter.VarUInt(-1));
        Reject<ArgumentOutOfRangeException>(() => SaveWriter.VarUInt(1 << 30));
    }

    [Test]
    static void ArrayEncodesCompletePropertyAndRelativeRuns()
    {
        Check.Equal("200A0021", Convert.ToHexString(SaveWriter.Array(10, new Dictionary<int, int>())));
        var cells = new Dictionary<int, int> { [5] = 4, [1] = 2, [0] = 1, [3] = 3 };
        Check.Equal("20170023040801000200220403002204040021", Convert.ToHexString(SaveWriter.Array(23, cells, 'H')));
        Check.Equal("201100220101FF21", Convert.ToHexString(SaveWriter.Array(17, new Dictionary<int, int> { [63] = 255 }, 'B')));
        Check.Equal("2013002204FFFFFF7F21", Convert.ToHexString(SaveWriter.Array(19, new Dictionary<int, int> { [0] = int.MaxValue }, 'I')));
        Reject<OverflowException>(() => SaveWriter.Array(17, new Dictionary<int, int> { [0] = 256 }, 'B'));
        Reject<OverflowException>(() => SaveWriter.Array(23, new Dictionary<int, int> { [0] = -1 }, 'H'));
    }

    [Test]
    static void PlayerSaveMatchesSyntheticPythonVectors()
    {
        Check.Equal("000B000B00FF", Convert.ToHexString(SaveWriter.EncodePlayerSave()));
        Check.Equal("000B000B00FF", Convert.ToHexString(SaveWriter.EncodePlayerSave(safeAtbs: new Dictionary<int, int>())));
        var save = SaveWriter.EncodePlayerSave(onlyId: 0x0102030405060708, accountId: ulong.MaxValue,
            characterName: "中A", sceneId: 513, gzsIndex: 0, positionXyz: [1, -2, 0.5f],
            totalPlayTime: uint.MaxValue, lastLeaveTime: 1,
            safeAtbs: new Dictionary<int, int> { [59] = -1, [58] = 0, [42] = 3, [0] = int.MinValue, [1] = int.MaxValue });
        Check.Equal("000B000B000101000000803F010200000000C00103000000003F0104000807060504030201" +
            "010500FFFFFFFFFFFFFFFF0107000CD6D041010900FFFFFFFF200A0023040800000080FFFFFF7F" +
            "22A003000000233C0800000000FFFFFFFF21011A0001000000011C00010201240000FF", Convert.ToHexString(save));
    }

    [Test]
    static void PlayerSaveRejectsInvalidFields()
    {
        Reject<ArgumentException>(() => SaveWriter.EncodePlayerSave(positionXyz: [1, 2]));
        Reject<ArgumentException>(() => SaveWriter.EncodePlayerSave(positionXyz: [0, float.NaN, 0]));
        foreach (var name in new[] { "", "x\0y", "\U0001F600" })
            Reject<ArgumentException>(() => SaveWriter.EncodePlayerSave(characterName: name));
        Reject<ArgumentException>(() => SaveWriter.EncodePlayerSave(safeAtbs: new Dictionary<int, int> { [2] = 0 }));
    }
}
