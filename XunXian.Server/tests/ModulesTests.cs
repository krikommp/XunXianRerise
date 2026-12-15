using System.Net;
using System.Net.Sockets;

namespace Server;

public static class ModulesTests
{
    [Test]
    public static void BoundaryAndRowPadding()
    {
        var targets = Enumerable.Repeat((6.0, 0.0), 9).ToArray();
        targets[8] = (-3, 4);
        byte[] bits = [255, 255, 255, 255];
        Sight.Visibility([(0, 0), (6, 0)], targets, 5, bits);
        Check.True(bits.SequenceEqual(new byte[] { 0, 1, 255, 0 }));
    }

    [Test]
    public static void OrderedFieldsRespectExclusiveHandoff()
    {
        double[] times = [5, 3, 3];
        int Poll(double now, double before) => CombatState.Field(times, now, before, 0.125);
        Check.Equal(1, Poll(2.875, 4));
        Check.Equal(~1, Poll(2.874, 4));
        Check.Equal(~1, Poll(4, 3.125));
        Check.Equal(1, Poll(4, double.NaN));
    }

    [Test]
    public static void EverySingleFreeSlotWraps()
    {
        for (byte cursor = 0; cursor <= 100; cursor++)
        for (byte slot = 1; slot <= 100; slot++)
        {
            UInt128 used = ~((UInt128)1 << (slot - 1));
            Check.Equal(slot, CombatState.Serial(cursor, unchecked((ulong)used), (ulong)(used >> 64)));
        }
        Check.Equal((byte)0, CombatState.Serial(0, ulong.MaxValue, ulong.MaxValue));
    }

    [Test]
    public static void LockExpiryAndTies()
    {
        Check.Equal((2, true), CombatState.Select([10, 10, 2], 2, 5, 4));
        Check.Equal((0, false), CombatState.Select([10, 10, 2], 2, 5, 5));
        Check.Equal((1, false), CombatState.Select([2, 10, 10], 3, 6, 5));
    }

    [Test]
    public static void CapacityAndPercent()
    {
        Check.Equal(0L, CombatState.Change(0, 10, false, false, true, 25));
        Check.Equal(8L, CombatState.Change(15, -50, true, true, false, 25));
        Check.Equal((1L << 30) - 21474836, CombatState.Change(1L << 30, 2, true, true, false, 1));
    }

    [Test]
    public static void ContactPrecedesRecovery()
    {
        Check.Equal(2.0, CombatState.Finish(2, true, 1, 3, 4, 1, 9));
        Check.Equal(6.0, CombatState.Finish(2, false, 0, 3, 4, 1, 9));
        Check.Equal(9.0, CombatState.Finish(2, false, 0, 3, 0, 1, 9));
    }

    [Test]
    public static void EqualKeysKeepLegacyHeapOrder()
    {
        Impact[] heap = new Impact[5];
        int count = 0;
        for (ulong token = 0; token < 5; token++)
        {
            heap[count++] = new Impact(1, 2, 3, 4, token);
            Check.True(CombatState.Heap(heap.AsSpan(0, count), false));
        }
        foreach (ulong token in new ulong[] { 0, 2, 4, 1, 3 })
        {
            Check.Equal(token, heap[0].Token);
            Check.True(CombatState.Heap(heap.AsSpan(0, count), true));
            count--;
        }
    }

    private static bool Rejected(Gateway.Error expected, Action action)
    {
        try { action(); }
        catch (Gateway.GatewayException error) { return error.Reason == expected; }
        return false;
    }

    [Test]
    public static void VectorsAndBounds()
    {
        Check.Equal((byte)0xd7, Gateway.Checksum([1]));
        Check.Equal((byte)0xd2, Gateway.Checksum([1, 2, 3, 4]));
        Check.True(Gateway.SceneText(3, 4220, -1).SequenceEqual(
            new byte[] { 113, 255, 3, 2, 1, 124, 16, 0, 0, 1, 255, 255, 255, 255 }));
        var rx = new Gateway.Plain(37, 3, 1);
        byte[] raw = rx.Encode(0, [7]);
        Check.True(raw.AsSpan(1, 3).SequenceEqual(new byte[] { 6, 43, 1 }));
        Check.True(Rejected(Gateway.Error.Payload, () => rx.Encode(1, [1, 2])));
        Check.True(Rejected(Gateway.Error.Frame, () => rx.Feed(raw.AsMemory(0, 7))));
        raw[0] ^= 1;
        Check.True(Rejected(Gateway.Error.Frame, () => rx.Feed(raw)));
    }

    [Test]
    public static void Loopback()
    {
        using var a = new UdpClient(new IPEndPoint(IPAddress.Loopback, 0));
        using var b = new UdpClient(new IPEndPoint(IPAddress.Loopback, 0));
        b.Client.ReceiveTimeout = 2000;
        var destination = (IPEndPoint)b.Client.LocalEndPoint!;
        (ushort Seq, bool Fresh, bool Ack)[] cases =
            [(65535, true, true), (65535, false, true), (65534, false, false), (0, true, true)];
        foreach (byte channel in new byte[] { 2, 3 })
        {
            var tx = new Gateway.Plain(37, channel, 1017);
            var rx = new Gateway.Plain(37, channel, 1017) { Next = 65534 };
            byte[] data = Gateway.SceneText(9, 196, 50);
            foreach (var (seq, fresh, ack) in cases)
            {
                byte[] raw = tx.Encode(seq, data);
                a.Send(raw, raw.Length, destination);
                IPEndPoint? from = null;
                byte[] received = b.Receive(ref from);
                Check.True(a.Client.LocalEndPoint!.Equals(from));
                var got = rx.Feed(received);
                if (fresh || channel == 3)
                    Check.True(got.Payload is { } payload && payload.Span.SequenceEqual(data));
                else
                    Check.True(got.Payload is null);
                Check.Equal(ack && channel == 2, got.AckDue);
            }
        }
    }
}
