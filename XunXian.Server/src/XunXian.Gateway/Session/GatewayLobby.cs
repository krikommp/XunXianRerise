using System.Buffers.Binary;
using Server;
using XunXian.Persistence;

namespace XunXian.Gateway.Session;

public static class GatewayLobby
{
    public static readonly byte[] CapturedLineList = Convert.FromHexString(
        "70070100000004ccb0c0c7ff010000010900000004bdbbd2d7ffff00000000");

    public const int FixtureModel = 4;
    public const int FixtureLevel = 1;
    public const int FixtureCareer = 3;

    public static byte[] FixturePlayerData(
        ulong characterId,
        ulong accountId,
        string characterName,
        int sceneId,
        int gzsIndex,
        (float X, float Y, float Z) positionXyz,
        (int Model, int Level, int Career) appearance)
    {
        var blob = SaveWriter.EncodePlayerSave(
            onlyId: characterId,
            accountId: accountId,
            characterName: characterName,
            sceneId: (ushort)sceneId,
            gzsIndex: (byte)gzsIndex,
            positionXyz: new[] { positionXyz.X, positionXyz.Y, positionXyz.Z });
        return SavedPlayerState.UpdateAttributes(blob, new Dictionary<int, int>
        {
            [PlayerAttributeIds.Model] = appearance.Model,
            [PlayerAttributeIds.Level] = appearance.Level,
            [PlayerAttributeIds.Career] = appearance.Career,
            [PlayerAttributeIds.LineFlag] = 1,
            [PlayerAttributeIds.GzsIndex] = gzsIndex,
        });
    }

    public static byte[] CharacterPreview(ulong characterId, byte[] playerBlob, bool originalClient = false)
    {
        var payload = originalClient ? global::Server.CharacterPreview.Encode(playerBlob) : playerBlob;
        var frame = new byte[12 + payload.Length];
        frame[0] = 0x70;
        frame[1] = 0x04;
        frame[2] = 0x00;
        frame[3] = 0x00;
        BinaryPrimitives.WriteUInt64LittleEndian(frame.AsSpan(4, 8), characterId);
        payload.CopyTo(frame, 12);
        return frame;
    }
}
