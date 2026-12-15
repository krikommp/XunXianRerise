using static Server.SavedQuests;

namespace Server;

static class SavedQuestTests
{
    // Synthetic player_save_codec.py fixtures, with the common stream framing factored out.
    static byte[] Save(string groups = "") => Convert.FromHexString("000B000B00" + groups + "FF");

    [Test]
    static void QuestFlagsPreserveAdjacentPairsAndSparseCells()
    {
        const string packed = "200B002204E421";
        var blob = Save(packed);
        for (int id = 0; id < 4; id++) Check.Equal(id, ReadStatus(blob, id));
        Check.True(UpdateStatus(blob, 4, 0) == blob);
        var updated = UpdateStatus(blob, 1, 3);
        Check.True(updated.SequenceEqual(Save(packed + "200B002204EC21")));
        Check.True(UpdateStatus(updated, 1, 3) == updated);
        var last = UpdateStatus(updated, 12799, 3);
        Check.True(last.SequenceEqual(Save(packed + "200B002204EC21200B00220132C021")));
        Check.Equal(3, ReadStatus(last, 12799));
        Check.Equal(3, ReadStatus(last, 1));
        Check.Equal(2, ReadStatus(last, 2));
        Check.Equal(0, ReadStatus(Save(packed + "020B00"), 3));
    }

    [Test]
    static void QuestUnitDeltasMatchPythonCodec()
    {
        const string add = "104D001300FF2C011032547698BADCFE000000000000000011";
        const string update = "104D001200FF2C011032547698BADCFE000000000000FFFF11";
        var active = AppendUnit(Save(), 300, 0xFEDCBA9876543210UL, 255);
        Check.True(active.SequenceEqual(Save(add)));
        var progressed = UpdateProgress(active, 300, 3, 65535);
        Check.True(progressed.SequenceEqual(Save(add + update)));
        var removed = RemoveUnit(progressed, 300);
        Check.True(removed.SequenceEqual(Save(add + update + "104D00142C0111")));
        Check.Equal(0, ReadUnits(removed).Count);
    }

    [Test]
    static void QuestReplayClearsOldUnitsAndPreservesOtherProgress()
    {
        var blob = Save("104D0013000007000100000000000000000000000000000011" + "024D00" +
            "104D0013A50908001032547698BADCFE010002002C01FFFF" +
            "13000009000200000000000000000000000000000014090011");
        var units = ReadUnits(UpdateProgress(blob, 8, 0, 42));
        Check.Equal(1, units.Count);
        var unit = units[8];
        Check.Equal(0xA5, unit.Flags);
        Check.Equal(9, unit.Timeout);
        Check.Equal(8, unit.QuestId);
        Check.Equal(0xFEDCBA9876543210UL, unit.OnlyId);
        Check.True(unit.Progress.SequenceEqual(new ushort[] { 42, 2, 300, 65535 }));
    }

    static void Reject(string code, Action action)
    {
        try { action(); }
        catch (InvalidDataException e) when (e.Message == code) { return; }
        throw new Exception($"Expected {code}");
    }

    [Test]
    static void InvalidQuestFlagsAreRejected()
    {
        Reject("QUEST_FLAG_INDEX", () => ReadStatus(Save(), -1));
        Reject("QUEST_FLAG_INDEX", () => UpdateStatus(Save(), 12800, 1));
        Reject("QUEST_FLAG_STATUS", () => UpdateStatus(Save(), 1, -1));
        Reject("QUEST_FLAG_STATUS", () => UpdateStatus(Save(), 1, 4));
        Reject("QUEST_FLAG_CAPACITY", () => ReadStatus(Save("200B002205320121"), 0));
    }

    [Test]
    static void InvalidQuestUnitsAndProgressAreRejected()
    {
        var blob = AppendUnit(Save(), 1, 7, 0);
        Reject("QUEST_FLAG_INDEX", () => AppendUnit(blob, 0, 8, 0));
        Reject("QUEST_FLAG_INDEX", () => AppendUnit(blob, 12800, 8, 0));
        Reject("INVALID_UINT64", () => AppendUnit(blob, 2, 0, 0));
        Reject("INVALID_UINT8", () => AppendUnit(blob, 2, 8, -1));
        Reject("INVALID_UINT8", () => AppendUnit(blob, 2, 8, 256));
        Reject("QUEST_ALREADY_ACTIVE", () => AppendUnit(blob, 1, 8, 0));
        Reject("QUEST_DUPLICATE_ONLY_ID", () => AppendUnit(blob, 2, 7, 0));
        Reject("QUEST_PROGRESS", () => UpdateProgress(blob, 1, -1, 0));
        Reject("QUEST_PROGRESS", () => UpdateProgress(blob, 1, 4, 0));
        Reject("QUEST_PROGRESS", () => UpdateProgress(blob, 1, 0, -1));
        Reject("QUEST_PROGRESS", () => UpdateProgress(blob, 1, 0, 65536));
        Reject("QUEST_NOT_ACTIVE", () => RemoveUnit(blob, 2));
        try { UpdateProgress(blob, 2, 0, 1); }
        catch (KeyNotFoundException) { return; }
        throw new Exception("Expected missing quest key");
    }
}
