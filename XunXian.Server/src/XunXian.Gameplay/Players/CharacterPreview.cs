using System.Text;

namespace Server;

public static class CharacterPreview
{
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936,
        EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;

    /// <summary>Frame-bounded version-11 character-list preview, without the save's terminal FF.</summary>
    public static byte[] Encode(byte[] blob)
    {
        var document = SaveDocument.Parse(blob);
        var cells = document.Cells(10);
        var attributes = SaveWriter.Array(10, Enumerable.Range(0, 96)
            .ToDictionary(i => i, i => cells.GetValueOrDefault(i)));

        using var output = new MemoryStream();
        output.Write(blob.AsSpan(0, 5));
        bool wroteAttributes = false;
        foreach (var (id, record) in document.Records())
        {
            switch (id)
            {
                case 10:
                    // The first operation, including a clear, anchors the final attribute snapshot.
                    if (!wroteAttributes) output.Write(attributes);
                    wroteAttributes = true;
                    break;
                case 7 when record[0] == 1:
                    // The low two bits of the validated byte count encode its width minus one.
                    int offset = 3 + 1 + (record[3] & 3);
                    byte[] name = Encoding.Convert(Gbk, Encoding.UTF8, record, offset, record.Length - offset);
                    output.Write(record.AsSpan(0, 3));
                    output.Write(SaveWriter.VarUInt(name.Length));
                    output.Write(name);
                    break;
                case 1 or 2 or 3 or 4 or 5 or 7 or 28 or 36 or 37 or 39:
                    output.Write(record);
                    break;
            }
        }
        if (!wroteAttributes) output.Write(attributes);
        return output.ToArray();
    }

    /// <summary>Frame-bounded version-11 world-load projection matching Python player_save_for_client(..., snapshot_items=True).</summary>
    public static byte[] EncodeWorldLoad(byte[] blob)
    {
        var document = SaveDocument.Parse(blob);
        var (units, _) = SavedInventory.Read(blob);

        using var output = new MemoryStream();
        output.Write(blob.AsSpan(0, 5));
        foreach (var (id, record) in document.Records())
        {
            if (id == 74) continue;
            if (id == 7 && record[0] == 1)
            {
                int offset = 3 + 1 + (record[3] & 3);
                byte[] name = Encoding.Convert(Gbk, Encoding.UTF8, record, offset, record.Length - offset);
                output.Write(record.AsSpan(0, 3));
                output.Write(SaveWriter.VarUInt(name.Length));
                output.Write(name);
                continue;
            }
            output.Write(record);
        }

        if (units.Count > 0)
        {
            output.WriteByte(0x10);
            output.WriteByte(74);
            output.WriteByte(0);
            foreach (var unit in units.Values)
            {
                output.WriteByte(0x13);
                output.WriteByte(0x01);
                output.Write(unit.Raw.Slice(1, 20));
                output.Write([0, 0, 0]);
                output.Write(unit.Raw.Slice(24));
            }
            output.WriteByte(0x11);
        }
        return output.ToArray();
    }
}
