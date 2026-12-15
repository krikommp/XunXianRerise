using System.Buffers.Binary;
using Server;
using XunXian.Gateway.Session;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed class InventoryQuestHandler
{
    private readonly SavedScene? scene;

    public InventoryQuestHandler(SavedScene? scene)
    {
        this.scene = scene;
    }

    public IReadOnlyList<OutboundDelivery> HandleWorldInventoryOrQuest(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        if (body.Length == 12 && body[0] == 0x4A && body[1] == 0x10)
        {
            ushort source = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
            ushort destination = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(4, 2));
            int quantity = BinaryPrimitives.ReadInt32LittleEndian(body.Slice(6, 4));
            ushort stackLimit = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(10, 2));
            MoveBagItem(session, source, destination, quantity, stackLimit);
            int rev = scene != null && session.SceneMember != null ? (int)scene.Revision(session.SceneMember) : 0;
            return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(58, rev))];
        }

        if (body.Length == 10 && body[0] == 0x4A && body[1] == 0x11)
        {
            int questId = BinaryPrimitives.ReadInt32LittleEndian(body.Slice(2, 4));
            int status = BinaryPrimitives.ReadInt32LittleEndian(body.Slice(6, 4));
            SetQuestStatus(session, questId, status);
            return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(59, status))];
        }

        return [];
    }

    public string MoveBagItem(GatewayPeerSession session, ushort source, ushort destination, int quantity, int stackLimit)
    {
        if (scene == null || session.SceneMember == null) return "";
        return scene.MoveItem(
            session.SceneMember,
            scene.Revision(session.SceneMember),
            session.NextOperationId++,
            source,
            destination,
            quantity,
            stackLimit);
    }

    public string SetQuestStatus(GatewayPeerSession session, int questId, int status)
    {
        if (scene == null || session.SceneMember == null) return "";
        return scene.SetQuestStatus(
            session.SceneMember,
            scene.Revision(session.SceneMember),
            session.NextOperationId++,
            questId,
            status);
    }
}
