using XunXian.Gateway.Session;
using XunXian.Protocol;
using XunXian.Gateway.Transport;

namespace Server;

static class ClientRequestTests
{
    [Test]
    static void lobby_line_list_packs_all_entries_with_one_terminator()
    {
        var lines = new GmsLineList([new(1, "贪狼"), new(2, "破军")]);
        var expected = Convert.FromHexString("70070100000004CCB0C0C7FF010000010200000004C6C6BEFCFF0100000100");
        Check.True(NativeAppCodecs.EncodeServerMessage(lines).SequenceEqual(expected));
    }

    [Test]
    static void lobby_fields_and_results_match_original_layout()
    {
        byte[] create = [0x67, 0x1E, 4, 3, 2, 0xCF, 0xC9, 3, 0x23, 1, 0xCD, 0xAB, 2];
        Check.True(NativeAppCodecs.DecodeClientRequest(0, create, 2, false) is
            GmsCreateCharRequest("仙", 3, 0x123, 0xABCD, 2));
        try
        {
            NativeAppCodecs.DecodeClientRequest(0, create.AsSpan(0, create.Length - 1), 2, false);
            throw new Exception("truncated create accepted");
        }
        catch (WireException) { }
        Check.True(NativeAppCodecs.EncodeCreateCharacterResult(true).SequenceEqual(new byte[] { 0x70, 4, 3, 0 }));
        Check.True(NativeAppCodecs.EncodeCreateCharacterResult(false).SequenceEqual(new byte[] { 0x70, 4, 3, 1 }));
        Check.True(NativeAppCodecs.EncodeSelectLineResult(true).SequenceEqual(new byte[] { 0x70, 8, 1 }));
        Check.True(NativeAppCodecs.EncodeSelectLineResult(false).SequenceEqual(new byte[] { 0x70, 8, 0 }));
    }

    [Test]
    static void world_commands_route_by_type_line_and_length()
    {
        byte[] packet = [0x66, 2, 0x29, 0, 0x34, 0x12, 0x78, 0x56, 1, 2, 3];
        IClientRequest? Command(byte kind)
        {
            packet[3] = kind;
            return NativeAppCodecs.DecodeClientRequest(0, packet, 2, true);
        }
        Check.True(Command(2) is AcceptQuest(0x1234));
        Check.True(Command(6) is CompleteQuest(0x1234));
        Check.True(Command(10) is MoveItem(0x1234, 0x5678) { Quantity: 0x0201 });
        Check.True(Command(11) is UseItem(0x1234) { Target: 0x5678, Argument: 3 });
        Check.True(Command(14) is TakeAllLoot);
        Check.True(Command(27) is ReviveAtPortal);
        Check.True(Command(35) is CancelState(0x1234));
        Check.True(Command(44) is ToggleAvatar(0x5678) { Position: 0x1234 });
        Check.True(NativeAppCodecs.DecodeClientRequest(0, packet, 1, true) == null);
        Check.True(NativeAppCodecs.DecodeClientRequest(0, packet, 2, false) == null);
        Check.True(NativeAppCodecs.DecodeClientRequest(0, packet.AsSpan(0, 10), 2, true) == null);
        Check.True(Command(0xFE) == null);
        Check.True(NativeAppCodecs.DecodeClientRequest(0, [0x66, 0xFF, 0x49, 0x34, 0x12], 2, true) is SelectTarget(0x1234));
        Check.True(NativeAppCodecs.DecodeClientRequest(0, [0x66, 0xFF, 0x47, 7], 2, true) == null);
    }

    [Test]
    static void original_client_inventory_operations_preserve_wire_fields()
    {
        IClientRequest? Decode(string hex) => NativeAppCodecs.DecodeClientRequest(
            0, Convert.FromHexString(hex), 1, true);

        Check.True(Decode("66FF290BC8000000000000") is UseItem(200) { Target: 0, Argument: 0 });
        Check.True(Decode("66FF290BCE000000000000") is UseItem(206) { Target: 0, Argument: 0 });
        Check.True(Decode("66FF290AD9001807000000") is MoveItem(217, 1816) { Quantity: 0 });
        Check.True(Decode("66FF292C18072B01000000") is ToggleAvatar(299) { Position: 1816 });
        Check.True(Decode("66FF4A0211004900CA0000000000000000000000000000000000000000001F152544DD4DAE43A6EBE743120100000000202200000000")
            is WorldSkillTaskCommand { SkillId: 17, TargetId: 73, Argument: 202 });
    }

    [Test]
    static void original_client_envelope_does_not_change_shared_packet()
    {
        var move = new MoveMethod(0x1234, 2);
        byte[] packet = NativeAppCodecs.EncodeServerMessage(move);
        Check.True(NativeAppCodecs.EncodeForClient(move, 0, true).SequenceEqual(new byte[] { 0x70, 0x84, 0x34, 0x12, 2 }));
        Check.True(NativeAppCodecs.EncodeForClient(move, 0, false).SequenceEqual(packet));
        Check.True(NativeAppCodecs.EncodeForClient(move, 1, true).SequenceEqual(packet));
        byte[] original = NativeAppCodecs.EncodeForClient(packet, 0, true);
        Check.True(original.SequenceEqual(new byte[] { 0x70, 0x84, 0x34, 0x12, 2 }));
        Check.True(packet.SequenceEqual(new byte[] { 0x71, 0x84, 0x34, 0x12, 2 }));
        Check.True(ReferenceEquals(packet, NativeAppCodecs.EncodeForClient(packet, 1, true)));
        Check.True(ReferenceEquals(packet, NativeAppCodecs.EncodeForClient(packet, 0, false)));
        var rejection = NativeAppCodecs.EncodeServerMessage(new SkillRejected(SkillRejection.OutOfRange));
        Check.Equal(61, rejection.Length);
        Check.True(rejection.Take(5).SequenceEqual(new byte[] { 0x71, 0xBA, 0, 0x8A, 0 }));
    }
}
