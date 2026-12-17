using XunXian.Protocol;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;

namespace Server;

public static class CharacterPreviewTests
{
    // Synthetic player_save_for_client(full_attributes=True) vectors, with zero runs abbreviated.
    private const string Header = "000b000b00";
    private const string Dense = "200a0023048101";
    private static string Zeros(int cells) => new('0', cells * 8);

    [Test]
    public static void GatewayPreservesLobbyAndWorldLoadBytes()
    {
        const string saved = Header + "01070010d1b0cfc9ff";
        const string client = Header + "01070018e5afbbe4bb99";
        var snapshot = new CharacterSaveSnapshot(Convert.FromHexString(saved));

        Check.Equal("700400002a00000000000000" + saved, Convert.ToHexStringLower(
            NativeAppCodecs.EncodeServerMessage(new GmsCharacterListEntry(42, snapshot))));
        Check.Equal("700400002a00000000000000" + client + Dense + Zeros(96) + "21", Convert.ToHexStringLower(
            NativeAppCodecs.EncodeServerMessage(new GmsCharacterListEntry(42, snapshot, OriginalClient: true))));
        Check.Equal("71c900000704030201" + saved, Convert.ToHexStringLower(
            NativeAppCodecs.EncodeServerMessage(new WorldLoad(snapshot, WorldLoadMode.SavedSnapshot, 7, 0x01020304))));
        Check.Equal("71c900010704030201" + client, Convert.ToHexStringLower(
            NativeAppCodecs.EncodeServerMessage(new WorldLoad(snapshot, WorldLoadMode.ClientSnapshot, 7, 0x01020304))));
    }

    private static void Compare(string input, string expected)
    {
        byte[] blob = Convert.FromHexString(Header + input + "ff");
        Check.Equal(Header + expected, Convert.ToHexStringLower(CharacterPreview.Encode(blob)));
        Check.Equal(Header + input + "ff", Convert.ToHexStringLower(blob));
    }

    [Test]
    public static void PreviewFiltersWorldRecordsAndTranscodesName()
    {
        const string identity = "0101000000803f010200000000400103000000404001040007000000000000000105000800000000000000";
        Compare(identity + "01070010d1b0cfc901090012000000200a0022040100000022e8feffffff21011a0013000000" +
                "011c00110001240002012500030126000401270005104b0014010011024a00",
            identity + "01070018e5afbbe4bb99" + Dense + "01000000" + Zeros(58) + "feffffff" + Zeros(36) +
                "21011c001100012400020125000301270005");
    }

    [Test]
    public static void PreviewWritesFinalCellsAtFirstAttributeRecordAndPreservesScalarHistory()
    {
        Compare("200a002204010000002200ffffffff21011c000100020a00020700011c000200200a00228101feffffff210107000441",
            Dense + Zeros(95) + "feffffff21011c000100020700011c0002000107000441");
    }

    [Test]
    public static void PreviewAppendsMissingAttributesWithoutTerminator()
    {
        Compare("", Dense + Zeros(96) + "21");
    }
}
