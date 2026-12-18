using XunXian.Gateway.Session;
using XunXian.Protocol;
using XunXian.Gateway.Transport;

namespace Server;

static class ClientRequestTests
{
    [Test]
    static void skill_start_matches_python_wire_length()
    {
        var packet = NativeAppCodecs.EncodeServerMessage(new SkillStart(75, 3007, 48, 0x84, 88, 90, 1, 1, 16));
        Check.Equal(31, packet.Length);
        Check.True(packet.SequenceEqual(Convert.FromHexString("71884B00BF0B300084580000005A000000803F0000803F1000000000000000")));
    }

    [Test]
    static void actor_posture_matches_python_wire_layout()
    {
        var packet = NativeAppCodecs.EncodeServerMessage(new ActorPosture(0x1234, ActorPostureStatus.Knockup, -0x1234567, 0x12345678));
        Check.Equal(13, packet.Length);
        Check.True(packet.SequenceEqual(Convert.FromHexString("718E34120599BADCFE78563412")));
        Check.Equal((byte)0, ActorPostureStatus.Normal);
        Check.Equal((byte)1, ActorPostureStatus.Knockdown);
        Check.Equal((byte)2, ActorPostureStatus.StandUp);
        Check.Equal((byte)3, ActorPostureStatus.Knockback);
        Check.Equal((byte)4, ActorPostureStatus.KnockbackDown);
        Check.Equal((byte)5, ActorPostureStatus.Knockup);
        Check.Equal((byte)6, ActorPostureStatus.Guard);
    }

    [Test]
    static void target_skill_start_matches_python_wire_layout()
    {
        var packet = NativeAppCodecs.EncodeServerMessage(new TargetSkillStart(0x1234, 0x5678, 0x9ABC, 0x81, 0x89ABCDEF, 0x2345));
        Check.Equal(15, packet.Length);
        Check.True(packet.SequenceEqual(Convert.FromHexString("718734127856BC9A81EFCDAB894523")));
    }

    [Test]
    static void skill_start_with_method_82_matches_python_wire_layout()
    {
        var packet = NativeAppCodecs.EncodeServerMessage(new SkillStart(0x1234, 0x5678, 0x9ABC, 0x82, 0x89ABCDEF, 0x2345,
            1.5f, -2.5f, 0x0102030405060708UL));
        Check.Equal(31, packet.Length);
        Check.True(packet.SequenceEqual(Convert.FromHexString("718834127856BC9A82EFCDAB8945230000C03F000020C00807060504030201")));
    }

    [Test]
    static void revival_move_matches_python_wire_length_and_zero_speed()
    {
        var packet = NativeAppCodecs.EncodeServerMessage(new RevivalMove(75, 1, 2, 3, 16));
        Check.Equal(29, packet.Length);
        Check.True(packet.AsSpan(0, 25).SequenceEqual(Convert.FromHexString("71814B00060000803F00000040000040401000000000000000")));
        Check.True(packet.AsSpan(25).SequenceEqual(new byte[4]));
    }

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
        Check.True(Command(27) is ReviveAtPortal(0x1234));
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
    static void revive_at_portal_preserves_wire_mode()
    {
        Check.Equal((ushort)0, new ReviveAtPortal().Mode);
        Check.True(NativeAppCodecs.DecodeClientRequest(0, Convert.FromHexString("66FF291B00000401020304"), 2, true) is ReviveAtPortal(0));
        Check.True(NativeAppCodecs.DecodeClientRequest(0, Convert.FromHexString("66FF291B01000401020304"), 2, true) is ReviveAtPortal(1));
        Check.True(NativeAppCodecs.DecodeClientRequest(0, Convert.FromHexString("66FF291B04000401020304"), 2, true) is ReviveAtPortal(4));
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

        (SkillRejection Reason, ushort Code)[] expectedRejections =
        [
            (SkillRejection.Busy, 0x29),
            (SkillRejection.OutOfRange, 0x8A),
            (SkillRejection.Denied, 0x93),
            (SkillRejection.TargetUnavailable, 0x94),
            (SkillRejection.ActionCancelled, 0xD7),
            (SkillRejection.StateForbidden, 0xDD),
            (SkillRejection.RideRoleForbidden, 0x1B5),
            (SkillRejection.RideRequired, 0x37A),
            (SkillRejection.RideSkillUnavailable, 0x37B),
            (SkillRejection.PhysicalForbidden, 0x52E),
            (SkillRejection.SpellForbidden, 0x52F),
        ];
        foreach (var (reason, code) in expectedRejections)
        {
            byte[] encoded = NativeAppCodecs.EncodeServerMessage(new SkillRejected(reason));
            Check.Equal(61, encoded.Length);
            Check.Equal((byte)0x71, encoded[0]);
            Check.Equal((byte)0xBA, encoded[1]);
            Check.Equal((byte)0, encoded[2]);
            Check.Equal(code, System.Buffers.Binary.BinaryPrimitives.ReadUInt16LittleEndian(encoded.AsSpan(3, 2)));
        }

        Check.Equal((byte)3, CombatValueKind.IncomingDamage);
        Check.Equal((byte)4, CombatValueKind.IncomingCriticalDamage);
        Check.Equal((byte)5, CombatValueKind.Damage);
        Check.Equal((byte)6, CombatValueKind.CriticalDamage);
        Check.Equal((byte)7, CombatValueKind.ManaLoss);
        Check.Equal((byte)15, CombatValueKind.IncomingShieldAbsorb);
        Check.Equal((byte)17, CombatValueKind.TargetShieldAbsorb);
        Check.Equal((byte)19, CombatValueKind.LuckyDamage);
        Check.Equal((byte)50, CombatValueKind.IncomingHeal);
        Check.Equal((byte)51, CombatValueKind.IncomingCriticalHeal);
        Check.Equal((byte)52, CombatValueKind.PlayerResistSeconds);
        Check.Equal((byte)53, CombatValueKind.TargetResistSeconds);
        Check.Equal((byte)57, CombatValueKind.Heal);
        Check.Equal((byte)58, CombatValueKind.CriticalHeal);
    }
}
