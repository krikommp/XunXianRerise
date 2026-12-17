using XunXian.Protocol;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class OnlineChatTests
{
    [Test]
    static void private_chat_selects_a_reachable_player_across_lines()
    {
        var saves = new OfflineControlPlane();
        using var game = new OnlineGame(saves)
        {
            Lines = new([new(1, new(1, 1), "一线"), new(2, new(1, 2), "二线")], 1)
        };
        GatewayPeerSession Enter(string account, int id, byte line)
        {
            GatewayCharacters.Seed(saves, account, (ulong)id);
            var peer = new GatewayPeerSession(id)
            {
                AccountId = CharacterDirectory.AccountId(account), CharacterId = (ulong)id,
                HandshakeState = PeerHandshakeState.Established
            };
            Check.True(game.Enter(peer.Player, saves.ReadSave(id.ToString())!, 60, line) != null);
            peer.WorldEpoch = peer.Player.SessionEpoch;
            return peer;
        }

        var sender = Enter("sender", 1, 1);
        var unavailable = Enter("duplicate", 2, 1);
        var receiver = Enter("receiver", 3, 2);
        receiver.Player.CharacterName = unavailable.Player.CharacterName = "剑客乙";
        sender.Player.CharacterName = "剑客甲";
        unavailable.HandshakeState = PeerHandshakeState.Closed;
        game.Disconnect(unavailable.Player, unavailable.WorldEpoch, interrupted: true);
        Check.True(unavailable.Player.InWorld);

        Check.True(game.SendPrivateMessage(new OnlinePlayer(), "剑客乙", "你好", [receiver.Player]) == null);
        Check.True(game.SendPrivateMessage(unavailable.Player, "剑客乙", "你好", [receiver.Player]) == null);
        Check.True(game.SendPrivateMessage(sender.Player, "剑客乙", "你好", []) == null);
        var found = game.SendPrivateMessage(sender.Player, "剑客乙", "你好", [unavailable.Player, receiver.Player])!;
        Check.Equal(new PrivateMessage(receiver.Player, "剑客甲", "你好", 0), found);

        var handlers = new GatewayPacketHandlers(game);
        var delivery = handlers.DispatchChannel(sender, 1, NativeAppCodecs.EncodePrivateChatReq("剑客乙", "你好"),
            [sender, unavailable, receiver]).Single();
        Check.Equal(receiver, delivery.Target);
        Check.Equal(1, delivery.Channel);
        var bytes = NativeAppCodecs.EncodeForClient(delivery.Message, 1, originalClient: true);
        Check.True(bytes.AsSpan(0, 3).SequenceEqual(new byte[] { 0xc9, 2, 1 }));
        Check.Equal(new PrivateChatDelivery("剑客甲", "你好", 0), NativeAppCodecs.DecodePrivateChatDelivery(bytes));
    }
}
