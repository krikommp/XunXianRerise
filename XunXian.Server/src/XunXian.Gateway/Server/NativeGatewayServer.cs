using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayServer
{
    public OfflineControlPlane ControlPlane { get; }
    public SavedScene? Scene { get; }
    public SkillCatalog? Skills { get; }
    public GatewayLineRouter LineRouter { get; }
    public GatewaySceneRegistry SceneRegistry { get; }
    public GatewayPacketHandlers Handlers { get; }
    public GatewaySightSync SightSync { get; } = new();
    public Dictionary<int, GatewayPeerSession> Sessions { get; } = [];

    public NativeGatewayServer(
        OfflineControlPlane? controlPlane = null,
        SavedScene? scene = null,
        SkillCatalog? skills = null,
        TrialCombatEngine? combatEngine = null,
        Func<ushort, byte, SavedScene?>? sceneResolver = null,
        IReadOnlySet<int>? clientSyncAttributeIds = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        FieldCombatEngine? fieldEngine = null,
        ItemUseRuntime? itemUseRuntime = null)
    {
        ControlPlane = controlPlane ?? new OfflineControlPlane();
        Scene = scene;
        Skills = skills;
        LineRouter = new GatewayLineRouter();
        SceneRegistry = new GatewaySceneRegistry();
        Handlers = new GatewayPacketHandlers(
            ControlPlane, LineRouter, SightSync, Scene, Skills, combatEngine,
            sceneResolver, clientSyncAttributeIds, tableRowLookup, fieldEngine, itemUseRuntime);
    }

    public GatewayPeerSession AdmitSession(int peerSlot, int clientId, ulong accountId, ulong characterId, string characterName)
    {
        var session = new GatewayPeerSession(peerSlot)
        {
            ClientId = clientId,
            AccountId = accountId,
            CharacterId = characterId,
            CharacterName = characterName,
        };
        Sessions[peerSlot] = session;
        return session;
    }

    public void DisconnectSession(int peerSlot)
    {
        if (Sessions.Remove(peerSlot, out var session))
        {
            SightSync.RemoveObserver(session.CharacterId);
        }
    }
}
