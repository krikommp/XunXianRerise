using XunXian.Gateway.Transport;
using XunXian.Protocol;
using System.Buffers.Binary;
using static Server.InventoryRuntime;

namespace Server;

static class InventoryMoveTests
{
    static readonly Dictionary<int, int> Capacities = new() { [1] = 30, [4] = 24, [5] = 0 };

    static InventoryUnit Item(ulong id, ushort template, ushort position, ushort quantity)
    {
        Span<byte> raw = stackalloc byte[140];
        raw.Fill(0xa5);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[2..], template);
        BinaryPrimitives.WriteUInt64LittleEndian(raw[4..], id);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[12..], position);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[14..], 3);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[16..], 5);
        BinaryPrimitives.WriteUInt16LittleEndian(raw[18..], quantity);
        return new(raw);
    }

    static int UnexpectedLimit(ushort template) => throw new Exception($"Unexpected stack lookup for {template}");

    [Test]
    static void MoveAndSwapPreserveRawUnitsAndRejectInvalidMoves()
    {
        var units = new[] { Item(1, 40, 200, 2), Item(2, 41, 201, 3) }.ToDictionary(x => x.Id);
        (ushort, ushort, int)[] invalid = [(200, 230, 0), (200, 1000, 0), (200, 1800, 0),
            (202, 200, 0), (200, 200, 0), (200, 202, 1)];
        foreach (var (source, destination, quantity) in invalid)
            Check.True(MoveSavedInventory(units, Capacities, source, destination, quantity, UnexpectedLimit) == null);

        var move = MoveSavedInventory(units, Capacities, 200, 800, 0, UnexpectedLimit)!;
        Check.Equal("71CC03C8002003", Convert.ToHexString(WorldNoticeCodec.Encode(move.Messages.Single())));
        var swap = MoveSavedInventory(move.Units, Capacities, 201, 800, 3, UnexpectedLimit)!;
        Check.Equal("71CC03C9002003", Convert.ToHexString(WorldNoticeCodec.Encode(swap.Messages.Single())));
        Check.True(swap.Units[1].Raw.SequenceEqual(Item(1, 40, 201, 2).Raw));
        Check.True(swap.Units[2].Raw.SequenceEqual(Item(2, 41, 800, 3).Raw));
        Check.True(units[1].Position == 200 && units[2].Position == 201);
    }

    [Test]
    static void MergeKeepsRemainderThenDeletesEmptySource()
    {
        var units = new[] { Item(1, 40, 200, 5), Item(2, 40, 201, 4) }.ToDictionary(x => x.Id);
        var partial = MoveSavedInventory(units, Capacities, 200, 201, 0, t => t == 40 ? 6 : UnexpectedLimit(t))!;
        Check.Equal(2, partial.Messages.Length);
        Check.Equal("71CC02C9000600", Convert.ToHexString(WorldNoticeCodec.Encode(partial.Messages[0])));
        Check.Equal("71CC02C8000300", Convert.ToHexString(WorldNoticeCodec.Encode(partial.Messages[1])));
        Check.True(partial.Units[1].Raw.SequenceEqual(Item(1, 40, 200, 3).Raw));
        Check.True(partial.Units[2].Raw.SequenceEqual(Item(2, 40, 201, 6).Raw));

        var merged = MoveSavedInventory(partial.Units, Capacities, 200, 201, 0, _ => 10)!;
        Check.Equal(2, merged.Messages.Length);
        Check.Equal("71CC02C9000900", Convert.ToHexString(WorldNoticeCodec.Encode(merged.Messages[0])));
        Check.Equal("71CC01C800", Convert.ToHexString(WorldNoticeCodec.Encode(merged.Messages[1])));
        Check.True(merged.Units.Single().Value.Raw.SequenceEqual(Item(2, 40, 201, 9).Raw));
    }

    [Test]
    static void RejectAmbiguousCellsAndZeroStacksButSwapFullStacks()
    {
        var units = new[] { Item(1, 40, 200, 2), Item(2, 40, 201, 6), Item(3, 40, 201, 0) }
            .ToDictionary(x => x.Id);
        Check.True(MoveSavedInventory(units, Capacities, 200, 201, 0, UnexpectedLimit) == null);
        Check.True(MoveSavedInventory(units, Capacities, 201, 202, 0, UnexpectedLimit) == null);
        units[3] = units[3].At(202);
        Check.True(MoveSavedInventory(units, Capacities, 202, 200, 0, UnexpectedLimit) == null);
        var swap = MoveSavedInventory(units, Capacities, 200, 201, 99, _ => 6)!;
        Check.Equal("71CC03C800C900", Convert.ToHexString(WorldNoticeCodec.Encode(swap.Messages.Single())));
        Check.True(swap.Units[1].Position == 201 && swap.Units[2].Position == 200);
    }
}
