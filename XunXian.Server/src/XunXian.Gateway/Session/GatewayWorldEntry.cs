using XunXian.Gateway.Transport;
using XunXian.Protocol;
using System.Buffers.Binary;
using System.Text;
using Server;
using XunXian.Core;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Gateway.Session;

public static class GatewayWorldEntry
{
    internal static byte[] Encode(ServerMessage message) => message switch
    {
        MoveMethod(var actor, var method) => EncodeMoveMethod(actor, method),
        SkillRejected(var reason) => EncodeSkillRejection(reason),
        PlayerBitFlag(var index, var enabled) => EncodePlayerBitFlag(index, enabled),
        EquipmentAppearanceChanged(var objectAutoId, var slot, var model) => EncodeEquipmentAppearance(objectAutoId, slot, model),
        FightStatus(var objectAutoId, var active) => EncodeFightStatus(objectAutoId, active),
        SwordState(var objectAutoId, var group, var serial, var remove, var duration, var tip) =>
            EncodeSwordState(objectAutoId, group, serial, remove, duration, tip),
        SkillStart(var actor, var skill, var target, var method, var seed, var yaw, var x, var z, var navigation) =>
            EncodeSkillStart(actor, skill, target, method, seed, yaw, x, z, navigation),
        TargetSkillStart(var actor, var skill, var target, var method, var seed, var yaw) =>
            EncodeTargetSkillStart(actor, skill, target, method, seed, yaw),
        ActorPosture(var actor, var status, var first, var second) => EncodeActorPosture(actor, status, first, second),
        Facing(var actor, var yaw) => EncodeFacing(actor, yaw),
        SkillStop(var actor, var yaw, var seed) => EncodeSkillStop(actor, yaw, seed),
        SceneInit(var sceneId, var sceneAutoId, var objectAutoId, var x, var z, var gameTime) =>
            EncodeSceneInit(sceneId, sceneAutoId, objectAutoId, x, z, gameTime),
        PlayerCreate(var objectAutoId, var model, var level, var career, var xyz, var navId, var onlyId, var name, var equipment, var moveMethod, var yaw) =>
            EncodePlayerCreate(objectAutoId, model, level, career, xyz, navId, onlyId, name, equipment, moveMethod, yaw),
        CharacterOutOfSight(var objectAutoId) => EncodeCharacterOutOfSight(objectAutoId),
        CharacterCreateFollowup(var objectAutoId) => EncodeCharacterCreateFollowup(objectAutoId),
        NpcCreate(var objectAutoId, var templateId, var level, var xyz, var navId, var name, var healthRatio, var manaRatio, var yaw) =>
            EncodeNpcCreate(objectAutoId, templateId, level, xyz, navId, name, healthRatio, manaRatio, yaw),
        CombatValue(var targetAutoId, var amount, var kind) => EncodeCombatValue(targetAutoId, amount, kind),
        CharacterDeath(var targetAutoId) => EncodeCharacterDeath(targetAutoId),
        TargetSelection(var actorAutoId, var targetAutoId) => EncodeUntarget(actorAutoId, targetAutoId),
        LootDialog(var corpseAutoId) => EncodeLootDialog(corpseAutoId),
        GroundMovement(var actor, var mode, var point, var navigation, var speed) =>
            EncodeGroundMove(actor, mode, point, navigation, speed),
        RevivalMove(var actorAutoId, var x, var y, var z, var navId) => EncodeGroundMove(actorAutoId, 6, new Vec3F(x, y, z), navId, 0f),
        RevivalClear(var actorAutoId) => EncodeRevivalClear(actorAutoId),
        QuestStatus(var questId, var status) => EncodeQuestStatus(questId, status),
        QuestEntry(var questId, var timeout) => EncodeQuestAdded(questId, timeout),
        SceneText(var talkId, var value, var messageType) => EncodeSceneText(talkId, value, messageType),
        WorldLoad load => EncodeLoadData(load),
        _ => WorldNoticeCodec.Encode(message)
    };

    private static readonly Encoding GbkEncoding = CodePagesEncodingProvider.Instance.GetEncoding(936)
        ?? CodePagesEncodingProvider.Instance.GetEncoding(54936)!;
    private static readonly Encoding Gb18030Encoding = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    private static byte[] EncodeMoveMethod(ushort actor, byte method)
    {
        byte[] packet = [0x71, 0x84, 0, 0, method];
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(2), actor);
        return packet;
    }

    private static byte[] EncodeSkillRejection(SkillRejection reason)
    {
        var packet = new byte[61];
        packet[0] = 0x71;
        packet[1] = 0xBA;
        ushort code = reason switch
        {
            SkillRejection.Busy => 0x29,
            SkillRejection.OutOfRange => 0x8A,
            SkillRejection.Denied => 0x93,
            SkillRejection.TargetUnavailable => 0x94,
            SkillRejection.ActionCancelled => 0xD7,
            SkillRejection.StateForbidden => 0xDD,
            SkillRejection.RideRoleForbidden => 0x1B5,
            SkillRejection.RideRequired => 0x37A,
            SkillRejection.RideSkillUnavailable => 0x37B,
            SkillRejection.PhysicalForbidden => 0x52E,
            SkillRejection.SpellForbidden => 0x52F,
            _ => throw new ArgumentOutOfRangeException(nameof(reason))
        };
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(3), code);
        return packet;
    }


    private static byte[] EncodePlayerBitFlag(ushort index, bool enabled)
    {
        var buf = new byte[6];
        buf[0] = 0x71; buf[1] = 0xB7; buf[2] = 5;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), index);
        buf[5] = enabled ? (byte)1 : (byte)0;
        return buf;
    }

    private static byte[] EncodeEquipmentAppearance(ushort objectAutoId, byte slot, ushort model)
    {
        var buf = new byte[7];
        buf[0] = 0x71; buf[1] = 0x89;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), objectAutoId);
        buf[4] = (byte)(slot << 1);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(5, 2), model);
        return buf;
    }

    private static byte[] EncodeFightStatus(ushort objectAutoId, bool active)
    {
        var buf = new byte[19];
        buf[0] = 0x71; buf[1] = 0x85;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), objectAutoId);
        buf[4] = 1;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(5, 2), active ? (ushort)1 : (ushort)0);
        return buf;
    }

    private static byte[] EncodeSwordState(ushort objectAutoId, ushort group, ushort serial, bool remove, int duration = -1, int tip = 0)
    {
        if (remove)
        {
            var buf = new byte[9];
            buf[0] = 0x71; buf[1] = 0x8F;
            BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), objectAutoId);
            buf[4] = 1;
            BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(5, 2), group);
            BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(7, 2), serial);
            return buf;
        }
        var add = new byte[25];
        add[0] = 0x71; add[1] = 0x8F;
        BinaryPrimitives.WriteUInt16LittleEndian(add.AsSpan(2, 2), objectAutoId);
        add[4] = 0;
        BinaryPrimitives.WriteUInt16LittleEndian(add.AsSpan(5, 2), group);
        BinaryPrimitives.WriteUInt16LittleEndian(add.AsSpan(7, 2), serial);
        BinaryPrimitives.WriteInt32LittleEndian(add.AsSpan(17, 4), duration);
        BinaryPrimitives.WriteInt32LittleEndian(add.AsSpan(21, 4), tip);
        return add;
    }

    private static byte[] EncodeSkillStart(ushort actor, ushort skill, ushort target, byte method, uint seed, ushort yaw, float x, float z, ulong navigation)
    {
        var buf = new byte[31];
        WriteSkillStartHeader(buf, 0x88, actor, skill, target, method, seed, yaw);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(15, 4), x);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(19, 4), z);
        BinaryPrimitives.WriteUInt64LittleEndian(buf.AsSpan(23, 8), navigation);
        return buf;
    }

    private static byte[] EncodeTargetSkillStart(ushort actor, ushort skill, ushort target, byte method, uint seed, ushort yaw)
    {
        var packet = new byte[15];
        WriteSkillStartHeader(packet, 0x87, actor, skill, target, method, seed, yaw);
        return packet;
    }

    private static void WriteSkillStartHeader(Span<byte> packet, byte opcode, ushort actor, ushort skill, ushort target,
        byte method, uint seed, ushort yaw)
    {
        packet[0] = 0x71;
        packet[1] = opcode;
        BinaryPrimitives.WriteUInt16LittleEndian(packet[2..], actor);
        BinaryPrimitives.WriteUInt16LittleEndian(packet[4..], skill);
        BinaryPrimitives.WriteUInt16LittleEndian(packet[6..], target);
        packet[8] = method;
        BinaryPrimitives.WriteUInt32LittleEndian(packet[9..], seed);
        BinaryPrimitives.WriteUInt16LittleEndian(packet[13..], yaw);
    }

    private static byte[] EncodeActorPosture(ushort actor, byte status, int first, int second)
    {
        var packet = new byte[13];
        packet[0] = 0x71;
        packet[1] = 0x8E;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(2), actor);
        packet[4] = status;
        BinaryPrimitives.WriteInt32LittleEndian(packet.AsSpan(5), first);
        BinaryPrimitives.WriteInt32LittleEndian(packet.AsSpan(9), second);
        return packet;
    }

    private static byte[] EncodeFacing(ushort actor, ushort yaw)
    {
        var packet = new byte[6];
        packet[0] = 0x71;
        packet[1] = 0x83;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(2), actor);
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(4), (ushort)(0x8000 | yaw));
        return packet;
    }

    private static byte[] EncodeSkillStop(ushort actor, ushort yaw, uint seed = 0)
    {
        var packet = new byte[15];
        packet[0] = 0x71;
        packet[1] = 0x87;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(2), actor);
        BinaryPrimitives.WriteUInt32LittleEndian(packet.AsSpan(9), seed);
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(13), yaw);
        return packet;
    }

    private static byte[] EncodeLoadData(WorldLoad message)
    {
        var snapshot = message.Snapshot.Data;
        ReadOnlySpan<byte> playerData = message.Mode == WorldLoadMode.ClientSnapshot
            ? CharacterDirectory.EncodeWorldLoad(snapshot)
            : snapshot;
        var buf = new byte[9 + playerData.Length];
        buf[0] = 0x71; buf[1] = 0xC9; buf[2] = 0; buf[3] = (byte)message.Mode; buf[4] = message.Flag;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(5, 4), message.Value);
        playerData.CopyTo(buf.AsSpan(9));
        return buf;
    }

    private static byte[] EncodeSceneInit(ushort sceneId, ushort sceneAutoId, ushort objectAutoId, float x, float z, uint gameTime)
    {
        if (!float.IsFinite(x) || !float.IsFinite(z))
            throw new ArgumentException("scene init coordinates must be finite");
        var buf = new byte[21];
        buf[0] = 0x71; buf[1] = 0xCA; buf[2] = 0;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), sceneId);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(5, 2), sceneAutoId);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(7, 2), objectAutoId);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(9, 4), x);
        BinaryPrimitives.WriteSingleLittleEndian(buf.AsSpan(13, 4), z);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(17, 4), gameTime);
        return buf;
    }

    private static byte[] EncodePlayerCreate(
        ushort objectAutoId,
        ushort model,
        byte level,
        byte career,
        (float X, float Y, float Z) xyz,
        ulong navId,
        ulong onlyId,
        string name,
        ushort[]? equipment = null,
        byte moveMethod = 1, ushort yaw = 0)
    {
        var rawName = GbkEncoding.GetBytes(name);
        if (rawName.Length is < 1 or > 31 || rawName.Contains((byte)0))
            throw new ArgumentException("player create requires a GBK name of at most 31 bytes");

        var frame = new byte[112];
        frame[0] = 0x71;
        frame[1] = 0xB4;
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(2, 2), objectAutoId);
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(4, 2), model);
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(6), (ushort)(1 | yaw << 1));
        frame[8] = moveMethod;
        frame[9] = level;
        int ratios = 100 | (100 << 7) | (100 << 14);
        frame[10] = (byte)(ratios & 0xff);
        frame[11] = (byte)((ratios >> 8) & 0xff);
        frame[12] = (byte)((ratios >> 16) & 0xff);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(13, 4), xyz.X);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(17, 4), xyz.Y);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(21, 4), xyz.Z);
        BinaryPrimitives.WriteUInt64LittleEndian(frame.AsSpan(25, 8), navId);
        BinaryPrimitives.WriteUInt64LittleEndian(frame.AsSpan(1 + 0x24, 8), onlyId);
        rawName.CopyTo(frame.AsSpan(1 + 0x2C));
        if (equipment != null)
        {
            for (int i = 0; i < Math.Min(8, equipment.Length); i++)
            {
                BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(1 + 0x4C + i * 2, 2), equipment[i]);
            }
        }
        frame[1 + 0x5C] = career;
        frame[1 + 0x6E] = 100;
        return frame;
    }

    private static byte[] EncodeCharacterOutOfSight(ushort objectAutoId)
    {
        var buf = new byte[5];
        buf[0] = 0x71; buf[1] = 0x80;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), objectAutoId);
        buf[4] = 2;
        return buf;
    }

    private static byte[] EncodeCharacterCreateFollowup(ushort objectAutoId)
    {
        var buf = new byte[19];
        buf[0] = 0x71; buf[1] = 0x85;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), objectAutoId);
        buf[4] = 0x22;
        return buf;
    }

    private static byte[] EncodeNpcCreate(
        ushort objectAutoId,
        ushort templateId,
        byte level,
        (float X, float Y, float Z) xyz,
        ulong navId,
        string name,
        int healthRatio = 100,
        int manaRatio = 100,
        ushort yaw = 0)
    {
        var rawName = Gb18030Encoding.GetBytes(name.Split('\0')[0]);
        if (rawName.Length > 31) rawName = rawName[..31];

        var frame = new byte[112];
        frame[0] = 0x71;
        frame[1] = 0xB4;
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(2, 2), objectAutoId);
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(4, 2), templateId);
        BinaryPrimitives.WriteUInt16LittleEndian(frame.AsSpan(6, 2), (ushort)(yaw << 1));
        frame[8] = 0;
        frame[9] = level;
        int ratios = (Math.Clamp(healthRatio, 0, 100) & 0x7f) | ((Math.Clamp(manaRatio, 0, 100) & 0x7f) << 7);
        frame[10] = (byte)(ratios & 0xff);
        frame[11] = (byte)((ratios >> 8) & 0xff);
        frame[12] = (byte)((ratios >> 16) & 0xff);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(13, 4), xyz.X);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(17, 4), xyz.Y);
        BinaryPrimitives.WriteSingleLittleEndian(frame.AsSpan(21, 4), xyz.Z);
        BinaryPrimitives.WriteUInt64LittleEndian(frame.AsSpan(25, 8), navId);
        rawName.CopyTo(frame.AsSpan(45));
        frame[111] = 0;
        return frame;
    }

    private static byte[] EncodeCombatValue(ushort targetAutoId, uint amount, byte kind)
    {
        var buf = new byte[9];
        buf[0] = 0x71; buf[1] = 0x91;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), targetAutoId);
        BinaryPrimitives.WriteUInt32LittleEndian(buf.AsSpan(4, 4), amount);
        buf[8] = kind;
        return buf;
    }

    private static byte[] EncodeCharacterDeath(ushort targetAutoId)
    {
        var buf = new byte[5];
        buf[0] = 0x71; buf[1] = 0x80;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), targetAutoId);
        buf[4] = 1;
        return buf;
    }

    private static byte[] EncodeUntarget(ushort actorAutoId, ushort targetAutoId = 0)
    {
        var buf = new byte[6];
        buf[0] = 0x71; buf[1] = 0x86;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), actorAutoId);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(4, 2), targetAutoId);
        return buf;
    }

    private static byte[] EncodeLootDialog(ushort corpseAutoId)
    {
        var buf = new byte[61];
        buf[0] = 0x71; buf[1] = 0xBA; buf[2] = 7;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), corpseAutoId);
        return buf;
    }

    private static byte[] EncodeGroundMove(ushort actor, byte mode, Vec3F point, ulong navigation, float speed)
    {
        var packet = new byte[29];
        packet[0] = 0x71;
        packet[1] = 0x81;
        BinaryPrimitives.WriteUInt16LittleEndian(packet.AsSpan(2), actor);
        packet[4] = mode;
        BinaryPrimitives.WriteSingleLittleEndian(packet.AsSpan(5), point.X);
        BinaryPrimitives.WriteSingleLittleEndian(packet.AsSpan(9), point.Y);
        BinaryPrimitives.WriteSingleLittleEndian(packet.AsSpan(13), point.Z);
        BinaryPrimitives.WriteUInt64LittleEndian(packet.AsSpan(17), navigation);
        BinaryPrimitives.WriteSingleLittleEndian(packet.AsSpan(25), speed);
        return packet;
    }

    private static byte[] EncodeRevivalClear(ushort actorAutoId)
    {
        var buf = new byte[19];
        buf[0] = 0x71; buf[1] = 0x85;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(2, 2), actorAutoId);
        buf[4] = 13;
        return buf;
    }

    private static byte[] EncodeQuestStatus(ushort questId, byte status)
    {
        var buf = new byte[6];
        buf[0] = 0x71; buf[1] = 0xB7; buf[2] = 4;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), questId);
        buf[5] = status;
        return buf;
    }

    private static byte[] EncodeQuestAdded(ushort questId, byte timeout = 0)
    {
        var buf = new byte[6];
        buf[0] = 0x71; buf[1] = 0xCB; buf[2] = 7;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), questId);
        buf[5] = timeout;
        return buf;
    }

    private static byte[] EncodeSceneText(int talkId, int value = 0, byte messageType = 9)
    {
        var buf = new byte[14];
        buf[0] = 0x71; buf[1] = 0xFF; buf[2] = messageType; buf[3] = 2; buf[4] = 1;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(5, 4), talkId);
        buf[9] = 1;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(10, 4), value);
        return buf;
    }
}
