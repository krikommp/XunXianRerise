using XunXian.Runtime.ControlPlane;
using XunXian.Persistence;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Protocol;
using XunXian.Runtime.Scenes;
using System.Text;

namespace Server;

static class GatewayCharacters
{
    internal static void Seed(OfflineControlPlane plane, string account, ulong id, float x = 0, float z = 0)
    {
        plane.WriteSave(id.ToString(), SavedPlayerState.UpdateAttributes(SaveWriter.EncodePlayerSave(id, OfflineCharacters.AccountId(account),
            account, sceneId: 1, gzsIndex: 1, positionXyz: [x, 0, z]), new Dictionary<int, int>
            {
                [PlayerAttributeIds.Model] = 4, [PlayerAttributeIds.Level] = 1, [PlayerAttributeIds.Career] = 3,
                [PlayerAttributeIds.Health] = 1000, [PlayerAttributeIds.Mana] = 500, [10] = 100
            }));
    }

    internal static void Learn(OfflineControlPlane plane, ulong id, int skill)
    {
        var key = id.ToString();
        plane.WriteSave(key, SavedSkills.GrantPlayerSkills(plane.ReadSave(key)!, [skill]).Blob);
    }

    [Test]
    static void original_character_list_includes_owned_previews_and_preserves_selection()
    {
        var plane = new OfflineControlPlane(null);
        Seed(plane, "roster", 42);
        Seed(plane, "roster", 43);
        Seed(plane, "other", 44);
        var handlers = new GatewayPacketHandlers(new OnlineGame(plane));
        using var game = handlers.Game;
        var peer = new GatewayPeerSession(1) { OriginalClient = true };
        void Send(byte[] body) => handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, body), [peer]);
        Send(NativeAppCodecs.EncodeGmsLoginReq("roster", "pw"));
        var replies = handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq()), [peer]);
        var previews = replies.Select(reply => reply.Message).OfType<GmsCharacterListEntry>().ToArray();
        Check.Equal(2, previews.Length);
        Check.True(previews.Select(preview => preview.CharacterId).SequenceEqual(new ulong[] { 42, 43 }));
        Check.True(previews.All(preview => preview.OriginalClient));
        Check.Equal(42UL, ((GmsCharInfoReply)replies[^1].Message).CharacterId);
        Check.Equal(42UL, peer.CharacterId);
        Send(NativeAppCodecs.EncodeGmsSelectCharReq(43));
        Check.Equal(43UL, peer.CharacterId);
        Check.Equal(43UL, peer.SelectedCharacterId!.Value);
        Send(NativeAppCodecs.EncodeGmsSelectCharReq(44));
        Check.Equal(43UL, peer.CharacterId);
        var refreshed = handlers.DispatchChannel(peer, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq()), [peer]);
        Check.Equal(2, refreshed.Count(reply => reply.Message is GmsCharacterListEntry));
        Check.Equal(43UL, ((GmsCharInfoReply)refreshed[^1].Message).CharacterId);
        Check.Equal(43UL, peer.CharacterId);
    }

    [Test]
    static void exit_delivery_projects_without_clearing_world_selection()
    {
        var peer = new GatewayPeerSession(1)
        {
            OriginalClient = true, WorldEpoch = 12, SelectedCharacterId = 42, SelectedLineIndex = 2,
            PendingStartTransactionId = 7,
        };
        var replaced = new GatewayPeerSession(2) { Player = peer.Player, Replaced = true };
        var duplicate = new GatewayPeerSession(3) { Player = peer.Player };
        WorldDelivery[] result = [new(peer.Player, new GmsEndGameReply(true))];
        var connections = new Dictionary<OnlinePlayer, GatewayPeerSession> { [peer.Player] = peer };

        void CheckProjection(OutboundDelivery[] projected)
        {
            Check.True(projected.SequenceEqual(new OutboundDelivery[]
            {
                new(peer, 0, new WorldReturnToSelectionNotice()), new(peer, 0, new GmsEndGameReply(true)),
            }));
            Check.Equal(12L, peer.WorldEpoch);
            Check.Equal<ulong?>(42, peer.SelectedCharacterId);
            Check.Equal<byte?>(2, peer.SelectedLineIndex);
            Check.Equal(7, peer.PendingStartTransactionId);
        }

        CheckProjection(GatewayPacketHandlers.Deliver(result, [replaced, peer, duplicate]));
        CheckProjection(GatewayPacketHandlers.Deliver(result, connections));
    }

    [Test]
    static void original_lobby_sends_configured_line_and_exit_notice_before_success()
    {
        var plane = new OfflineControlPlane();
        Seed(plane, "native-exit", 42);
        var handlers = new GatewayPacketHandlers(new OnlineGame(plane));
        using var game = handlers.Game;
        game.Lines = new([new(1, new(1, 1), "贪狼")], 1);
        var peer = new GatewayPeerSession(1)
        {
            OriginalClient = true,
            AccountId = OfflineCharacters.AccountId("native-exit"),
            CharacterId = 42,
            GzsIndex = 1,
            SelectedCharacterId = 42,
            LoggedIn = true
        };
        var list = handlers.Dispatch(peer, new ListLines(), [peer], 60).Single();
        byte[] line = NativeAppCodecs.EncodeForClient(list.Message, list.Channel, true);
        byte[] name = CodePagesEncodingProvider.Instance.GetEncoding(936)!.GetBytes("贪狼");
        byte[] expectedLine = [0x70, 0x07, 1, 0, 0, 0, 4, .. name, 0xff, 1, 0, 0, 1, 0];
        Check.True(line.SequenceEqual(expectedLine));

        game.Lines = new([new(1, new(1, 1), "贪狼"), new(2, new(2, 1), "破军")], 2);
        var sharedList = (GmsLineList)handlers.Dispatch(peer, new ListLines(), [peer], 60).Single().Message;
        Check.True(sharedList.Entries.SequenceEqual(new LobbyLine[] { new(2, "破军"), new(1, "贪狼") }));
        var routedPeer = new GatewayPeerSession(2) { LoggedIn = true, RoutedLine = 1 };
        var routedList = (GmsLineList)handlers.Dispatch(routedPeer, new ListLines(), [routedPeer], 60).Single().Message;
        Check.Equal(new LobbyLine(1, "贪狼"), routedList.Entries.Single());

        Check.True(game.Enter(peer.Player, plane.ReadSave("42")!, 60) != null);
        peer.WorldEpoch = peer.Player.SessionEpoch;
        peer.SelectedCharacterId = 42;
        peer.SelectedLineIndex = 2;
        peer.PendingStartTransactionId = 7;
        peer.Player.MoveTo(new(11, 0, 12), 1);
        var exit = handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(
            NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection()), [peer]);
        var messages = exit.Select(reply => NativeAppCodecs.EncodeForClient(reply.Message, reply.Channel, true)).ToArray();
        Check.Equal(2, messages.Length);
        Check.True(messages[0].AsSpan().SequenceEqual(new byte[] { 0x70, 0xc9, 0x01, 0x01 }));
        Check.True(messages[1].AsSpan().SequenceEqual(new byte[] { 0x70, 0x06, 0x01 }));
        Check.True(!peer.InWorld && peer.SelectedCharacterId == null);
        Check.Equal(0L, peer.WorldEpoch);
        Check.Equal<byte?>(null, peer.SelectedLineIndex);
        Check.Equal(0, peer.PendingStartTransactionId);
        Check.Equal(11f, (float)SaveDocument.Parse(plane.ReadSave("42")!).Scalar(1)!);
    }

    [Test]
    static void original_entry_keeps_transaction_and_filtered_attribute_order_on_takeover()
    {
        var plane = new OfflineControlPlane();
        Seed(plane, "entrant", 42);
        var handlers = new GatewayPacketHandlers(new OnlineGame(plane, clientSyncAttributeIds: new HashSet<int> { 8, 7 }));
        using var game = handlers.Game;
        var first = new GatewayPeerSession(1) { OriginalClient = true };
        var second = new GatewayPeerSession(2) { OriginalClient = true, RoutedLine = 1 };
        GatewayPeerSession[] peers = [first, second];
        IReadOnlyList<OutboundDelivery> Send(GatewayPeerSession peer, ILobbyRequest request) =>
            handlers.Dispatch(peer, request, peers, 60);
        IReadOnlyList<OutboundDelivery> Enter(GatewayPeerSession peer)
        {
            Send(peer, new GmsLoginRequest("entrant", "", "", [], "", "", false));
            Check.Equal(new GmsSelectCharReply(0, 42),
                Send(peer, new GmsSelectCharRequest(42, "")).Single().Message);
            var verify = (GmsStartVerification)Send(peer, new StartGame()).Single().Message;
            Check.Equal((byte)2, ((GmsStartResult)Send(peer, new ConfirmStart(verify.TransactionId))
                .Single().Message).ResultCode);
            Check.True(!peer.InWorld);
            Check.Equal(new GmsSelectLineResult(true), Send(peer, new SelectLine(1)).Single().Message);
            var entered = Send(peer, new ConfirmStart(verify.TransactionId));
            Check.True(entered.Take(7).Select(d => d.Message.GetType()).SequenceEqual(new[]
            {
                typeof(WorldLoad), typeof(PlayerAttribute), typeof(PlayerAttribute), typeof(SceneInit),
                typeof(PlayerCreate), typeof(CharacterCreateFollowup), typeof(GmsStartResult)
            }));
            Check.Equal(new PlayerAttribute(7, 1000), entered[1].Message);
            Check.Equal(new PlayerAttribute(8, 500), entered[2].Message);
            Check.True(peer.PendingStartTransactionId == 0);
            return entered;
        }

        Enter(first);
        first.Player.MoveTo(new(12, 0, 35), 1);
        int actor = first.AutoId;
        var resumed = Enter(second);
        Check.True(first.Replaced && !first.InWorld && second.InWorld);
        Check.True(ReferenceEquals(first.Player, second.Player));
        Check.Equal(actor, second.AutoId);
        Check.Equal(12f, second.Position.X);
        Check.Equal(0, resumed.Count(d => d.Target == first));
    }

    [Test]
    static void offline_character_requires_matching_owner_and_key()
    {
        var plane = new OfflineControlPlane(null);
        Seed(plane, "one", 42);
        var characters = new OfflineCharacters(plane);
        Check.Equal(42UL, characters.Resolve(OfflineCharacters.AccountId("one")));
        Check.True(characters.Resolve(OfflineCharacters.AccountId("two")) != 42);
        Check.True(characters.Read(OfflineCharacters.AccountId("two"), 42) == null);
        plane.WriteSave("43", plane.ReadSave("42")!);
        Check.True(characters.Read(OfflineCharacters.AccountId("one"), 43) == null);
    }
}

sealed class GatewaySkillFixture(int selfCooldown = 0) : IOnlineSkillRules
{
    public CastProgram Compile(int id, int rank, IReadOnlySet<int> states, bool targetDown, Func<int, int> draw, bool npc = false) =>
        id switch
        {
            2045 => new(2045, 2, 0, 15, false, .2, [new CastSpend(.1, 8, 30), new CastContact(.2, 15, 120, 0)]),
            4001 => new(4001, 0, 0, 20, false, 0, [new CastSpend(0, 8, 13), new CastContact(0, 20, 25, 0)]),
            4002 => new(4002, 0, 0, 5, true, 0, [new CastSpend(0, 8, 13), new CastContact(0, 5, 25, 0)]),
            4028 => new(4028, selfCooldown, 0, 0, false, 0, [new CastSpend(0, 8, 10), new CastState(0, 6002, 60, 0, 0)]),
            _ => throw new InvalidDataException()
        };
    public float ActorRadius(int template) => 0;
    public float GroundSpeed(int template, int column) => .2f;
    public bool HasWeapons(byte[] save, int flags) => flags == 0;
    public int NpcPhysicalDamage(int power, int level, CastContact hit, byte[] target) => (int)hit.Flat;
    public int PhysicalDamage(byte[] source, CastContact hit, int? template, byte[]? target, IEnumerable<ushort> activeGroups) => (int)hit.Flat;
    public RecoveryRules Recovery => throw new NotSupportedException();
}
