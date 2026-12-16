using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

public static class SavedLocation
{
    internal static V11Location Read(SaveDocument document) => new(
        document.Scalar(28) as ushort?, document.Scalar(36) as byte?,
        document.Scalar(1) as float?, document.Scalar(2) as float?, document.Scalar(3) as float?);

    public static byte[] RelocatePlayerSave(byte[] blob, int sceneId, int gzsIndex, IReadOnlyList<float> positionXyz)
    {
        var document = SaveDocument.Parse(blob);
        if (positionXyz is null) throw new ArgumentException("LOCATION_FIELDS_REQUIRED");
        if (positionXyz.Count != 3) throw new ArgumentException("INVALID_POSITION_XYZ");
        float x = positionXyz[0], y = positionXyz[1], z = positionXyz[2];
        if (!float.IsFinite(x) || !float.IsFinite(y) || !float.IsFinite(z))
            throw new ArgumentException("NONFINITE_POSITION");
        if (sceneId is < 0 or > ushort.MaxValue) throw new ArgumentException("INVALID_UINT16");
        if (gzsIndex is < 0 or > byte.MaxValue) throw new ArgumentException("INVALID_UINT8");

        var edit = new ScalarEdit(blob, document, (1, 4), (2, 4), (3, 4), (28, 2), (36, 1));
        WriteSingleLittleEndian(edit.Payload(1), x);
        WriteSingleLittleEndian(edit.Payload(2), y);
        WriteSingleLittleEndian(edit.Payload(3), z);
        WriteUInt16LittleEndian(edit.Payload(28), (ushort)sceneId);
        edit.Payload(36)[0] = (byte)gzsIndex;
        return edit.Result;
    }

    public static byte[] SetDeadArea(byte[] blob, int areaId)
    {
        if (areaId is < 0 or > ushort.MaxValue) throw new ArgumentException("INVALID_DEAD_AREA");
        var document = SaveDocument.Parse(blob);
        if (areaId == 0 && document.ScalarOffset(30) is null) return blob;
        var edit = new ScalarEdit(blob, document, (30, 2));
        WriteUInt16LittleEndian(edit.Payload(30), (ushort)areaId);
        return edit.Result;
    }

    // Keep earlier assignments and clears intact. Missing records go before FF in field order.
    private sealed class ScalarEdit
    {
        private readonly Dictionary<int, int> offsets = [];
        public byte[] Result { get; }
        public Span<byte> Payload(int id) => Result.AsSpan(offsets[id]);

        public ScalarEdit(byte[] blob, SaveDocument document, params (ushort Id, int Width)[] fields)
        {
            int length = blob.Length;
            foreach (var (id, width) in fields)
            {
                if (document.ScalarOffset(id) is int offset) offsets[id] = offset;
                else length += 3 + width;
            }
            if (length > SaveReader.Limit) throw new InvalidDataException("PLAYER_STREAM_LIMIT");
            Result = new byte[length];
            int cursor = blob.Length - 1;
            blob.AsSpan(0, cursor).CopyTo(Result);
            foreach (var (id, width) in fields)
            {
                if (offsets.ContainsKey(id)) continue;
                Result[cursor++] = 1;
                WriteUInt16LittleEndian(Result.AsSpan(cursor), id);
                cursor += 2;
                offsets[id] = cursor;
                cursor += width;
            }
            Result[^1] = 0xff;
        }
    }
}

internal readonly record struct V11Location(ushort? Scene, byte? Line, float? X, float? Y, float? Z);
