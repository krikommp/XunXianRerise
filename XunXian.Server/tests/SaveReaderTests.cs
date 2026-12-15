namespace Server;

static class SaveReaderTests
{
    private static byte[] Hex(string text) => Convert.FromHexString(text.Replace(" ", ""));
    private static byte[] Save(string records) => Hex("000b000b00" + records + "ff");

    private static void Reject(Action read)
    {
        try { read(); }
        catch (InvalidDataException) { return; }
        throw new Exception("Malformed save accepted");
    }

    [Test]
    static void ScalarWidthsClearsAndOwnership()
    {
        var source = Save("0101000000c03f 010400ffffffffffffffff 01070008b2e2 010900ffffffff 011c003412 012400ab 020900");
        var doc = SaveDocument.Parse(source);
        Check.Equal<int?>(8, doc.ScalarOffset(1));
        Check.Equal<int?>(27, doc.ScalarOffset(7));
        Check.True(doc.ScalarOffset(9) is null && doc.ScalarOffset(5) is null);
        Array.Clear(source);
        Check.Equal(1.5f, (float)doc.Scalar(1)!);
        Check.Equal(ulong.MaxValue, (ulong)doc.Scalar(4)!);
        Check.True(((byte[])doc.Scalar(7)!).SequenceEqual(Hex("b2e2")));
        Check.True(doc.Scalar(9) is null && doc.Property(9)!.SequenceEqual(Hex("020900")));
        Check.Equal((ushort)0x1234, (ushort)doc.Scalar(28)!);
        Check.Equal((byte)0xab, (byte)doc.Scalar(36)!);
        Check.True(doc.Property(5) is null);
        Array.Clear(doc.Property(28)!);
        Check.True(doc.Property(28)!.SequenceEqual(Hex("011c003412")));
    }

    [Test]
    static void SparseRunsMergeAndClear()
    {
        var doc = SaveDocument.Parse(Save("200a0022040100000021 020a00 200a00230808ffffffff0200000022080300000021 " +
            "200a00220c0000000021 2013002204ffffffff21 2014002204010203040506070821"));
        var cells = doc.Cells(10);
        Check.Equal(3, cells.Count);
        Check.Equal(-1, cells[1]);
        Check.Equal(0, cells[2]);
        Check.Equal(3, cells[5]);
        Check.Equal(-1, doc.Cells(19)[0]);
        Check.Equal(4294967295L, doc.Cells64(19)[0]);
        Check.Equal(0x0807060504030201L, doc.Cells64(20)[0]);
    }

    [Test]
    static void ReplacesHistoryAndAppendsMissing()
    {
        const string lists = "104a0014010203040506070811 104b001201000200030014020011";
        const string replacement = "0107001041424344";
        var doc = SaveDocument.Parse(Save("0107000441 " + lists + " 020700 0107000442 01240003"));
        Check.Equal(3, doc.Properties(7).Count());
        Check.True(doc.Properties(7).ElementAt(1).SequenceEqual(Hex("020700")));
        var changed = doc.Replace(7, Hex(replacement));
        Check.True(changed.SequenceEqual(Save(replacement + lists + "01240003")));
        var appended = SaveDocument.Parse(changed).Replace(9, Hex("010900ffffffff"));
        Check.True(appended.SequenceEqual(Save(replacement + lists + "01240003 010900ffffffff")));
        Check.Equal(uint.MaxValue, (uint)SaveDocument.Parse(appended).Scalar(9)!);
        Check.True(doc.Property(7)!.SequenceEqual(Hex("0107000442")));
        foreach (string bad in new[] { "", "01070004", "020900", "020700020900", "020700ff" })
            Reject(() => doc.Replace(7, Hex(bad)));
    }

    [Test]
    static void StrictFramingAndOperations()
    {
        var blob = Save("0106000101" + new string('0', 128) + " 201600220501ff21");
        Check.Equal(255, SaveDocument.Parse(blob).Cells(22)[64]);
        for (int i = 0; i < blob.Length; i++) Reject(() => SaveDocument.Parse(blob[..i]));
        Reject(() => SaveDocument.Parse(Hex("000a000b00ff")));
        foreach (string bad in new[]
        {
            "ff", "025d00", "031c00", "010a00", "20010021", "10010011", "0101000000807f",
            "0107000100", "010700ffffff7f", "200a0024", "200a0022000000000021", "200a0023040021",
            "200a002285010000000021", "2011002304ffffffff21", "104a0015", "104a0014000011", "104b00130011"
        }) Reject(() => SaveDocument.Parse(Save(bad)));
    }
}
