namespace Server;

/// <summary>An immutable snapshot of a complete version-11 player save.</summary>
public sealed class SaveDocument
{
    private readonly byte[] bytes;
    private readonly List<SaveRecord> records;

    private SaveDocument(byte[] blob)
    {
        bytes = (byte[])blob.Clone();
        records = new SaveReader(bytes).ReadDocument();
    }

    public static SaveDocument Parse(byte[] blob)
    {
        ArgumentNullException.ThrowIfNull(blob);
        if (blob.Length > SaveReader.Limit) throw new InvalidDataException("PLAYER_STREAM_HEADER");
        return new(blob);
    }

    /// <summary>Last encoded record including tag and id, even for a clear.</summary>
    public byte[]? Property(int propertyId)
    {
        var record = records.FindLast(r => r.Id == propertyId);
        return record.End == 0 ? null : bytes[record.Start..record.End];
    }

    internal IEnumerable<(int Id, byte[] Encoded)> Records()
    {
        foreach (var record in records)
            yield return (record.Id, bytes[record.Start..record.End]);
    }

    /// <summary>All complete encoded records for this id in wire order.</summary>
    public IEnumerable<byte[]> Properties(int propertyId)
    {
        foreach (var record in records)
            if (record.Id == propertyId) yield return bytes[record.Start..record.End];
    }

    /// <summary>Positions are float, other fixed fields unsigned, variable payloads byte[].</summary>
    public object? Scalar(int propertyId)
    {
        var record = records.FindLast(r => r.Id == propertyId);
        if (record.End == 0 || bytes[record.Start] != 1) return null;
        return new SaveReader(bytes).Scalar(record);
    }

    /// <summary>Payload offset in the original blob, excluding any variable-length prefix.</summary>
    public int? ScalarOffset(int propertyId)
    {
        var record = records.FindLast(r => r.Id == propertyId);
        if (record.End == 0 || bytes[record.Start] != 1) return null;
        return new SaveReader(bytes).ScalarOffset(record);
    }

    /// <summary>Explicit cells since the last clear, with unchecked low 32 bits.</summary>
    public IReadOnlyDictionary<int, int> Cells(int propertyId) =>
        Cells64(propertyId).ToDictionary(p => p.Key, p => unchecked((int)p.Value));

    /// <summary>Signed attributes, unsigned smaller cells and raw 64-bit patterns.</summary>
    public IReadOnlyDictionary<int, long> Cells64(int propertyId)
    {
        Dictionary<int, long> cells = [];
        var reader = new SaveReader(bytes);
        foreach (var record in records)
        {
            if (record.Id != propertyId) continue;
            if (bytes[record.Start] == 2) cells.Clear();
            else if (bytes[record.Start] == 0x20) reader.ApplyArray(record, cells);
        }
        return cells;
    }

    /// <summary>Returns a copy of this save with all records matching propertyIds removed; all other records stay byte-for-byte identical.</summary>
    public byte[] WithoutProperties(params ReadOnlySpan<int> propertyIds)
    {
        if (propertyIds.IsEmpty || !HasAnyProperty(propertyIds)) return (byte[])bytes.Clone();

        int length = bytes.Length;
        foreach (var record in records)
            if (propertyIds.Contains(record.Id)) length -= record.End - record.Start;

        var result = new byte[length];
        bytes.AsSpan(0, 5).CopyTo(result);
        int target = 5;
        foreach (var record in records)
        {
            if (propertyIds.Contains(record.Id)) continue;
            var encoded = bytes.AsSpan(record.Start, record.End - record.Start);
            encoded.CopyTo(result.AsSpan(target));
            target += encoded.Length;
        }
        result[target] = 0xff;
        return result;
    }

    public bool HasAnyProperty(params ReadOnlySpan<int> propertyIds)
    {
        foreach (var record in records)
            if (propertyIds.Contains(record.Id)) return true;
        return false;
    }

    /// <summary>Replace all occurrences at the first occurrence, or append before FF.</summary>
    public byte[] Replace(int propertyId, byte[] encodedProperty)
    {
        ArgumentNullException.ThrowIfNull(encodedProperty);
        if (encodedProperty.Length > SaveReader.Limit) throw new InvalidDataException("PLAYER_STREAM_LENGTH");
        int steps = new SaveReader(encodedProperty).ValidateReplacement(propertyId) + 1; // terminal FF
        int length = bytes.Length + encodedProperty.Length;
        foreach (var record in records)
        {
            if (record.Id == propertyId) length -= record.End - record.Start;
            else steps += record.Steps;
        }
        if (length > SaveReader.Limit) throw new InvalidDataException("PLAYER_STREAM_LENGTH");
        if (steps > SaveReader.MaxSteps) throw new InvalidDataException("OPERATION_LIMIT");

        var result = new byte[length];
        int source = 0, target = 0;
        foreach (var record in records)
        {
            if (record.Id != propertyId) continue;
            bytes.AsSpan(source, record.Start - source).CopyTo(result.AsSpan(target));
            target += record.Start - source;
            if (source == 0)
            {
                encodedProperty.CopyTo(result, target);
                target += encodedProperty.Length;
            }
            source = record.End;
        }
        if (source == 0)
        {
            source = bytes.Length - 1;
            bytes.AsSpan(0, source).CopyTo(result);
            encodedProperty.CopyTo(result, source);
            target = length - 1;
        }
        bytes.AsSpan(source).CopyTo(result.AsSpan(target));
        return result;
    }
}
