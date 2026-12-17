using XunXian.Gateway.Transport;
using XunXian.Protocol;
using System.Buffers.Binary;
using System.Security.Cryptography;

namespace Server;

static class EquipmentTests
{
    static InventoryUnit Unit(byte id, ushort position, byte wear = 4, byte flags = 0)
    {
        byte[] raw = new byte[140];
        raw[1] = 7;
        raw[2] = raw[4] = id;
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(12), position);
        raw[14] = wear;
        raw[16] = 11;
        raw[18] = 1;
        for (byte i = 0; i < 120; i++) raw[20 + i] = i;
        raw[20] = flags;
        return new InventoryUnit(raw);
    }

    static byte[] Save(params InventoryUnit[] items) => SavedInventory.Seed(
        Convert.FromHexString("000b000b00011c005700ff"), items, new Dictionary<int, int> { [1] = 6, [9] = 20 });

    static string[] Item(string category = "200", string model = "-1")
    {
        var cells = Enumerable.Repeat("", 43).ToArray();
        cells[2] = category;
        cells[5] = model;
        cells[42] = "1";
        for (int i = 1; i <= 6; i++) cells[18 + i] = i.ToString();
        return cells;
    }

    [Test]
    static void PythonSwapBindingAndUnequip()
    {
        // Python move_saved_equipment using ITEM_FIELDS.pack(7,id,id,pos,4,11,1) + bytes(range(120)).
        var save = Save(Unit(1, 200), Unit(2, 1800));
        void Verify(ushort source, ushort destination, string hash, params string[] packets)
        {
            var move = EquipmentRuntime.MoveSavedEquipment((_, _) => Item(), save, source, destination)!;
            Check.Equal(hash, Convert.ToHexStringLower(SHA256.HashData(move.Blob)));
            Check.True(move.Messages.Select(p => Convert.ToHexStringLower(WorldNoticeCodec.Encode(p))).SequenceEqual(packets));
        }
        Verify(200, 9, "1098f9a331feea05af9d0ece45f11d137fb1eb01330aa7e76827d6679c47eeb5",
            "71cc03c8000807", "71cc0608070501000000");
        Verify(1800, 200, "0a35851e35e8951e6b4f1ec58bfa813f01b5adf341b56b66541340ae815de469",
            "71cc030807c800", "71cc0608070501000000");
        Verify(1800, 201, "430116fd81d49d048d06769db72304096d03c7daf19394effc65e4d5d4890715", "71cc030807c900");
    }

    [Test]
    static void EligibilityAppliesOnlyToIncomingEquipment()
    {
        var cells = Item();
        cells[9] = "1*3";
        cells[10] = "2*4";
        cells[11] = "5";
        cells[13] = "1";
        SavedInventoryMove? Move(byte[] save, ushort from = 200, ushort to = 9) =>
            EquipmentRuntime.MoveSavedEquipment((_, _) => cells, save, from, to);
        var blob = Save(Unit(1, 200, flags: 8), Unit(2, 1800));
        Check.True(Move(blob) == null && Move(blob, 1800, 200) == null);
        Check.True(Move(blob, 1800, 201) != null);
        var eligible = SavedPlayerState.UpdateAttributes(blob, new Dictionary<int, int>
            { [33] = 3, [42] = 4, [1] = 5, [32] = 1 });
        Check.Equal(1, Move(eligible)!.Messages.Length);
        Check.True(Move(eligible, 200, 1801) == null && Move(eligible, 1800, 206) == null);
        Check.True(Move(SavedPlayerState.UpdateAttributes(eligible, new Dictionary<int, int> { [7] = -1 })) == null);
        cells[33] = "0";
        Check.True(Move(eligible) == null);
        cells = Item("999");
        Check.True(Move(blob) == null);
        cells = Item();
        Check.True(Move(Save(Unit(1, 200, flags: 16))) == null);
        Check.True(Move(Save(Unit(1, 200).WithQuantity(2))) == null);
    }

    [Test]
    static void sword_box_uses_fabao_slot_1811()
    {
        var cells = Item("101");
        var save = Save(Unit(1, 200));
        var moved = EquipmentRuntime.MoveSavedEquipment((_, _) => cells, save, 200, 9);
        Check.Equal((ushort)1811, moved!.Destination);
    }

    [Test]
    static void FlatFieldsIgnoreBrokenWrongSlotMissingAndAvatarItems()
    {
        var blob = Save(Unit(1, 1800), Unit(2, 1801), Unit(3, 1804, 0), Unit(4, 1805), Unit(5, 1815));
        var flat = EquipmentRuntime.FlatEquipmentAttributes((_, id) => id switch
        {
            3 => Item("204"), 4 => null, 5 => Item("300"), _ => Item()
        }, blob);
        Check.Equal(6, flat.Count);
        Check.True(new[] { flat[0], flat[1], flat[2], flat[3], flat[14], flat[15] }.SequenceEqual(new[] { 4, 3, 6, 5, 1, 2 }));
    }

    [Test]
    static void AppearanceUsesWireOrderDefaultsAndAvatarFlags()
    {
        var blob = Save(Unit(1, 1800), Unit(2, 1804, 0), Unit(3, 1805), Unit(4, 1811, 0),
            Unit(5, 1815, 0), Unit(6, 1816), Unit(7, 1819));
        IReadOnlyList<string>? Row(int table, int id) => table switch
        {
            141 when id == 10 => ["", "", "11*12*13*14*15*65537"],
            41 when id != 3 => Item(model: id == 1 ? "-1" : id.ToString()),
            _ => null
        };
        void Verify(int model, params ushort[] expected) =>
            Check.True(EquipmentAppearance.PlayerEquipmentAppearance(Row, blob, model).SequenceEqual(expected));
        Verify(10, 65535, 12, 0, 14, 15, 1, 4, 0);
        blob = SavedPlayerState.UpdateBitFlags(blob, new Dictionary<int, bool> { [298] = true, [299] = true, [300] = true });
        Verify(10, 5, 12, 0, 14, 7, 1, 4, 6);
        Verify(11, 5, 0, 0, 0, 7, 0, 4, 6);
    }
}
