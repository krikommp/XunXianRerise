using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayServer
{
    public OfflineControlPlane ControlPlane { get; }
    public GatewayPacketHandlers Handlers { get; }
    public SceneSightSync SightSync { get; } = new();
    public Dictionary<int, GatewayPeerSession> Sessions { get; } = [];

    public NativeGatewayServer(
        OfflineControlPlane? controlPlane = null,
        SavedScene? scene = null,
        Func<ushort, byte, SavedScene?>? sceneResolver = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        FieldCombatEngine? fieldEngine = null,
        ItemUseRuntime? itemUseRuntime = null,
        Func<double>? now = null)
    {
        ControlPlane = controlPlane ?? new OfflineControlPlane();
        Handlers = new GatewayPacketHandlers(
            ControlPlane, SightSync, scene,
            sceneResolver, clientSyncAttributeIds, tableRowLookup, fieldEngine, itemUseRuntime, now);
    }

    public void DisconnectSession(int peerSlot)
    {
        if (Sessions.Remove(peerSlot, out var session))
        {
            SightSync.RemoveObserver(session.CharacterId);
        }
    }
}
