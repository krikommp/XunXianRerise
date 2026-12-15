using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

internal readonly record struct SaveRecord(int Id, int Start, int End, int Steps);

internal ref struct SaveReader(ReadOnlySpan<byte> data)
{
    internal const int Limit = 16 * 1024 * 1024;
    internal const int MaxSteps = 1_000_000;
    private readonly ReadOnlySpan<byte> bytes = data;
    private int position;
    private int steps;

    // Version 11 SCHEMA_FIELDS, indexed by property id. Zero kinds allow clears only.
    private static readonly (int Kind, int Width)[] Schema =
    [
        (0,0), (1,4), (1,4), (1,4), (1,8), (1,8), (2,0), (3,0), (1,4), (1,4), // 0
        (4,4), (4,1), (4,1), (4,1), (4,1), (4,1), (4,1), (4,1), (4,2), (4,4), // 10
        (4,8), (4,1), (4,1), (4,2), (4,4), (4,2), (1,4), (1,4), (1,2), (1,2), // 20
        (1,2), (1,2), (1,2), (1,2), (1,2), (1,2), (1,1), (1,1), (1,1), (1,1), // 30
        (1,1), (1,1), (1,1), (1,4), (1,4), (1,4), (1,4), (1,4), (2,0), (2,0), // 40
        (4,4), (1,1), (1,1), (1,1), (1,1), (1,1), (1,2), (3,0), (3,0), (3,0), // 50
        (3,0), (3,0), (3,0), (1,8), (1,8), (1,1), (1,1), (3,0), (3,0), (4,4), // 60
        (1,1), (4,2), (4,2), (0,0), (5,140), (5,6), (5,204), (5,20), (5,8), (5,12), // 70
        (5,6), (5,12), (5,16), (5,12), (5,6), (5,76), (4,2), (1,1), (2,0), (1,1), // 80
        (1,1), (5,12), (5,24)
    ];

    private ReadOnlySpan<byte> Take(int count)
    {
        if (count > bytes.Length - position) throw new InvalidDataException("PLAYER_STREAM_TRUNCATED");
        var result = bytes.Slice(position, count);
        position += count;
        return result;
    }

    private int VarUInt()
    {
        if (position == bytes.Length) throw new InvalidDataException("VARUINT_TRUNCATED");
        int size = (bytes[position] & 3) + 1;
        var raw = Take(size);
        uint value = 0;
        for (int i = size - 1; i >= 0; i--) value = (value << 8) | raw[i];
        value >>= 2;
        if (size > 1 && value < (1u << (8 * (size - 1) - 2)))
            throw new InvalidDataException("NONCANONICAL_VARUINT");
        return (int)value;
    }

    private byte Operation()
    {
        if (++steps > MaxSteps) throw new InvalidDataException("OPERATION_LIMIT");
        return Take(1)[0];
    }

    internal List<SaveRecord> ReadDocument()
    {
        ReadOnlySpan<byte> header = [0, 11, 0, 11, 0];
        if (bytes.Length > Limit || !bytes.StartsWith(header)) throw new InvalidDataException("PLAYER_STREAM_HEADER");
        position = header.Length;
        List<SaveRecord> records = [];
        while (position < bytes.Length)
        {
            if (bytes[position] == 0xff)
            {
                Operation();
                if (position != bytes.Length) throw new InvalidDataException("TRAILING_STREAM_BYTES");
                return records;
            }
            records.Add(ReadRecord());
        }
        throw new InvalidDataException("MISSING_TERMINAL_FF");
    }

    internal int ValidateReplacement(int id)
    {
        if (bytes.IsEmpty) throw new InvalidDataException("EMPTY_PROPERTY");
        while (position < bytes.Length)
            if (ReadRecord().Id != id) throw new InvalidDataException("PROPERTY_ID_MISMATCH");
        return steps;
    }

    private SaveRecord ReadRecord()
    {
        int start = position, before = steps;
        byte tag = Operation();
        int id = ReadUInt16LittleEndian(Take(2));
        if (id >= Schema.Length) throw new InvalidDataException("UNKNOWN_PLAYER_PROPERTY");
        var (kind, width) = Schema[id];
        switch (tag)
        {
            case 2: break;
            case 1:
                if (kind is < 1 or > 3) throw new InvalidDataException("SCALAR_KIND_MISMATCH");
                var value = Take(kind == 1 ? width : VarUInt());
                if (id is >= 1 and <= 3 && !float.IsFinite(ReadSingleLittleEndian(value)))
                    throw new InvalidDataException("NONFINITE_POSITION");
                break;
            case 0x20:
                if (kind != 4) throw new InvalidDataException("ARRAY_KIND_MISMATCH");
                ReadArray(id, width, null);
                break;
            case 0x10:
                if (kind != 5) throw new InvalidDataException("LIST_KIND_MISMATCH");
                int keyWidth = width is 24 or 76 or 140 or 204 ? 8 : 2;
                while (true)
                {
                    byte op = Operation();
                    if (op == 0x11) break;
                    if (op is < 0x12 or > 0x14) throw new InvalidDataException("LIST_OPERATION");
                    Take(op == 0x14 ? keyWidth : width);
                }
                break;
            default: throw new InvalidDataException("UNKNOWN_PLAYER_TAG");
        }
        return new(id, start, position, steps - before);
    }

    // Decode only on request so a dense run needs no per-cell allocation during validation.
    internal int ScalarOffset(SaveRecord record)
    {
        position = record.Start + 3;
        if (Schema[record.Id].Kind != 1) VarUInt();
        return position;
    }

    internal object Scalar(SaveRecord record)
    {
        int offset = ScalarOffset(record);
        var (kind, width) = Schema[record.Id];
        var value = bytes[offset..record.End];
        if (kind != 1) return value.ToArray();
        if (record.Id is >= 1 and <= 3) return ReadSingleLittleEndian(value);
        return width switch
        {
            1 => (object)value[0],
            2 => ReadUInt16LittleEndian(value),
            4 => ReadUInt32LittleEndian(value),
            _ => ReadUInt64LittleEndian(value)
        };
    }

    internal void ApplyArray(SaveRecord record, Dictionary<int, long> cells)
    {
        position = record.Start + 3;
        ReadArray(record.Id, Schema[record.Id].Width, cells);
    }

    private void ReadArray(int id, int width, Dictionary<int, long>? cells)
    {
        int cursor = -1;
        while (true)
        {
            byte op = Operation();
            if (op == 0x21) return;
            if (op is not (0x22 or 0x23)) throw new InvalidDataException("ARRAY_OPERATION");
            int start = cursor + VarUInt();
            int count = op == 0x22 ? 1 : VarUInt();
            if (start < 0 || count is < 1 or > 1_000_000 || start + count > 1_000_000)
                throw new InvalidDataException("ARRAY_RANGE");
            cursor = start + count;
            if (id == 10 && cursor > 96) throw new InvalidDataException("ATB_CAPACITY");
            var run = Take(count * width);
            if (cells == null) continue;
            for (int i = start; i < cursor; i++, run = run[width..])
                cells[i] = width switch
                {
                    1 => run[0],
                    2 => ReadUInt16LittleEndian(run),
                    4 when id == 10 => ReadInt32LittleEndian(run),
                    4 => ReadUInt32LittleEndian(run),
                    _ => ReadInt64LittleEndian(run)
                };
        }
    }
}
