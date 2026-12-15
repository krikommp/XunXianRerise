using System.Buffers.Binary;

namespace Server;

public sealed partial class World
{
    // Read the old fixed-width XX80LOG1 events once, without ever updating the source.
    public static int ImportLegacy(string source, string destination)
    {
        using var input = File.OpenRead(source);
        Span<byte> header = stackalloc byte[8];
        input.ReadExactly(header);
        if (!header.SequenceEqual("XX80LOG1"u8) || (input.Length - 8) % 60 != 0)
            throw new InvalidDataException("Expected complete XX80LOG1 journal");
        if (File.Exists(destination)) throw new IOException("Destination already exists");
        var temp = destination + "." + Guid.NewGuid().ToString("N") + ".tmp";
        int count = 0;
        try
        {
            using (var world = new World(temp))
            {
                Span<byte> record = stackalloc byte[60];
                var words = new ulong[7];
                while (input.Position < input.Length)
                {
                    input.ReadExactly(record);
                    uint crc = uint.MaxValue;
                    foreach (byte b in record[..56])
                    {
                        crc ^= b;
                        for (int bit = 0; bit < 8; bit++) crc = (crc >> 1) ^ ((crc & 1) == 0 ? 0 : 0xedb88320u);
                    }
                    if (~crc != BinaryPrimitives.ReadUInt32LittleEndian(record[56..]))
                        throw new InvalidDataException($"Bad CRC at record {count + 1}");
                    for (int i = 0; i < words.Length; i++) words[i] = BinaryPrimitives.ReadUInt64LittleEndian(record[(i * 8)..]);
                    string command = world.DecodeLegacy(words);
                    world.Dispatch(command.Split(' '));
                    Require(!world.duplicate, "Duplicate legacy operation");
                    world.journal.Append(command);
                    count++;
                }
            }
            File.Move(temp, destination);
            return count;
        }
        finally { File.Delete(temp); }
    }

    private string DecodeLegacy(ulong[] record)
    {
        static string SlotName(ulong x) => x switch
        {
            <= 255 => x.ToString(), 256 => "weapon", 257 => "outfit",
            >= 512 and <= 65535 => $"equip-{x}", _ => throw Error("Invalid legacy slot")
        };
        static string Kind(ulong x) => x switch
        {
            1 => "weapon", 2 => "outfit", 3 => "consumable", 4 => "passive",
            >= 512 => SlotName(x), _ => throw Error("Invalid legacy item kind")
        };
        static string Point(ulong p) => $"{(int)(p >> 32)} {(int)p}";
        static string Scalar(ulong x) => TrialFloat(BitConverter.UInt32BitsToSingle(checked((uint)x)));
        static string Fields(ulong x) => $"{(ushort)x} {(ushort)(x >> 16)} {(ushort)(x >> 32)} {x >> 48}";
        var (tag, a, b, c, d, e, f) = (record[0], record[1], record[2], record[3], record[4], record[5], record[6]);
        string mutation = $"{a} {b} {c} {d}";
        if (tag is 3 or 5 or 6 or 7 or 11 or 12 or 13 or 14 or 31 or 32)
            Require(f == checked(c + 1), "Invalid legacy revision");
        return tag switch
        {
            1 when (d | e | f) == 0 => $"create-basic {a} {b} {Point(c)}",
            2 when (c | d | e | f) == 0 && b > 0 => $"enter {a} {actors[a].Account} {b - 1}",
            3 => $"move {mutation} {Point(e)}",
            4 => $"create {a} {b} {Point(c)} {Fields(d)} {Fields(e)} {Fields(f)}",
            5 => $"role-action {mutation} bag-move {SlotName((ushort)e)} {SlotName(e >> 16)}",
            6 => $"role-action {mutation} outfit {e}",
            7 => $"role-action {mutation} use {SlotName(e)}",
            8 when (e | f) == 0 => $"spawn {a} {c} {Point(b)} {d}",
            9 when (e | f) == 0 => $"define-quest {(ushort)a} {(ushort)(a >> 16)} {Point(b)} {(ushort)(a >> 32)} {a >> 48} {c} {d}",
            10 when (c | d | e | f) == 0 => $"define-skill {a} {Fields(b)}",
            11 => $"trial-action {mutation} cast {e >> 32} {(uint)e}",
            12 => $"trial-action {mutation} accept {e}",
            13 => $"trial-action {mutation} pickup {e}",
            14 => $"trial-action {mutation} turn-in {e}",
            15 when a >> 25 == 0 => $"define-loadout {(ushort)a} {Point(b)} {(byte)(a >> 16)} {a >> 24} {Fields(f)} {Fields(c)} {Fields(d)} {Fields(e)}",
            16 when f == 0 && e <= 3 => $"loadout-item {a} {SlotName(b)} {Kind(c)} {Fields(d)} {e & 1} {e >> 1}",
            17 when (d | e | f) == 0 && c <= uint.MaxValue => $"loadout-attribute {a} {b} {(int)c}",
            18 when (c | d | e | f) == 0 => $"loadout-skill {a} {b}",
            19 when (e | f) == 0 => $"loadout-shortcut {a} {b} {c} {d}",
            20 when (d | e | f) == 0 => $"create-configured {a} {b} {c}",
            21 when (e | f) == 0 => $"loadout-spawn {a} {Scalar(b)} {Scalar(c)} {Scalar(d)}",
            22 when f == 0 => $"create-positioned {a} {b} {Scalar(c)} {Scalar(d)} {Scalar(e)}",
            23 => $"move3 {mutation} {Scalar((uint)e)} {Scalar(e >> 32)} {Scalar(f)}",
            24 when f == 0 => $"define-cast-timing {a} {d} {b} {c}" + (e == 0 ? "" : $" {e}"),
            25 => $"cast-action {mutation} start {e >> 32} {(uint)e} {f}",
            26 => $"cast-action {mutation} release {e} {f}",
            27 => $"cast-action {mutation} impact {e} {f}",
            28 => $"cast-action {mutation} pay {e} {f}",
            29 => $"spawn3 {a} {b} {Scalar(d)} {Scalar(e)} {Scalar(f)} {c}",
            30 when (c | d | e | f) == 0 => $"respawn {a} {b}",
            31 => $"role-action {mutation} debit {e}",
            32 => $"fee {mutation} {e}",
            _ => throw new InvalidDataException($"Malformed legacy record tag {tag}")
        };
    }
}
