using XunXian.Gateway.Transport;
using XunXian.Protocol;
using System.Security.Cryptography;

namespace Server;

static class SavedInventoryTests
{
    const ulong SourceId = ulong.MaxValue - 2;

    // Python seed_player_inventory(encode_player_save(scene_id=87), units, {1:6, 4:2, 5:1}).
    // Each synthetic unit is ITEM_FIELDS.pack(7,999,id,pos,4,11,q) + bytes(range(120)).
    static byte[] Fixture() => Convert.FromBase64String(
        "AAsACwABHABXACARACIIBiMICAIBIRBKABMAB+cD/f/////////IAAQACwAFAAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj9AQUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVpbXF1eX2BhYmNkZWZnaGlqa2xtbm9wcXJzdHV2dxMAB+cDCAAAAAAAAADJAAQACwAEAAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj9AQUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVpbXF1eX2BhYmNkZWZnaGlqa2xtbm9wcXJzdHV2dxH/");

    [Test]
    static void SeedMatchesPythonAndClearsReplayInOrder()
    {
        byte[] blob = Fixture();
        var (units, flags) = SavedInventory.Read(blob);
        Check.Equal(2, units.Count);
        Check.Equal((ushort)5, units[SourceId].Quantity);
        Check.Equal((ushort)201, units[8].Position);
        Check.Equal(6, flags[1]);
        Check.Equal(2, flags[4]);
        Check.Equal(1, flags[5]);
        var seeded = SavedInventory.Seed(Convert.FromHexString("000b000b00011c005700ff"), [units[SourceId], units[8]], flags);
        Check.True(blob.SequenceEqual(seeded));
        byte[] cleared = [.. blob[..^1], 2, 74, 0, 2, 17, 0, 255];
        var replay = SavedInventory.Read(SavedInventory.Update(cleared, [], [units[8]]));
        Check.Equal(8UL, replay.Units.Keys.Single());
        Check.Equal(0, replay.Capacities.Count);
    }

    [Test]
    static void WholeSaveAndPacketsMatchPythonMoves()
    {
        // SHA-256 and packets from inventory_runtime.move_saved_inventory on the fixture.
        void Verify(ushort source, ushort destination, int limit, string hash, params string[] packets)
        {
            var result = SavedInventory.Move(Fixture(), source, destination, 0, _ => limit)!;
            Check.Equal(hash, Convert.ToHexStringLower(SHA256.HashData(result.Blob)));
            Check.True(result.Messages.Select(p => Convert.ToHexStringLower(WorldNoticeCodec.Encode(p))).SequenceEqual(packets));
        }
        Verify(200, 201, 6, "725edd3e13c94008bca24b158c1e5c7d339ce39ad132b16019f41c17c2f018ea", "71cc02c9000600", "71cc02c8000300");
        Verify(200, 201, 10, "013384a6e495a5dc0496656c1c9175332e540b910e390a1832f8835a603ee52b", "71cc02c9000900", "71cc01c800");
        Verify(201, 200, 4, "13d750438453403bccda67f9e8de1ed83acdf758c696b25fcd10cc11b42a5047", "71cc03c900c800");
        Verify(200, 800, 4, "9b54b7b258f37284aed643c12cc7e5c5fcd73002d5ff5543e7070c96790f3f7c", "71cc03c8002003");
    }

    [Test]
    static void MergeRemovesSourceAndRejectedMovesLeaveInputUntouched()
    {
        var blob = Fixture();
        var merged = SavedInventory.Move(blob, 200, 201, 0, _ => 10)!;
        var only = SavedInventory.Read(merged.Blob).Units.Values.Single();
        Check.Equal(8UL, only.Id);
        Check.Equal((ushort)9, only.Quantity);
        Check.True(SavedInventory.Move(merged.Blob, 200, 800, 0, _ => 10) == null);
        Check.True(SavedInventory.Move(blob, 200, 802, 0, _ => 10) == null);
        Check.True(blob.SequenceEqual(Fixture()));
    }
}
