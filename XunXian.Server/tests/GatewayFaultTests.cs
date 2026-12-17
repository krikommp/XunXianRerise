using System.Net;
using XunXian.Gateway.Server;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class GatewayFaultTests
{
    [Test]
    static async Task storage_error_does_not_end_udp_receive_loop()
    {
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(12));
        var directory = Directory.CreateTempSubdirectory("xx-gateway-fault-");
        try
        {
            var plane = new OfflineControlPlane(directory.FullName);
            GatewayCharacters.Seed(plane, "savefault", 321);
            GatewayCharacters.Seed(plane, "otherpeer", 322);
            var before = plane.ReadSave("321")!;
            await using var host = new NativeGatewayHost(new NativeGatewayServer(new OnlineGame(plane)));
            host.Start();
            await using var a = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await using var b = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await a.ConnectAsync(clientId: 1, ct: timeout.Token);
            await b.ConnectAsync(clientId: 2, ct: timeout.Token);
            await Phase4dGatewayNetworkTests.EnterWorldAsync(a, "savefault", 321);
            await Phase4dGatewayNetworkTests.EnterWorldAsync(b, "otherpeer", 322);
            var wait = TimeSpan.FromSeconds(3);
            _ = await a.ReceiveAppMessageAsync(wait, timeout.Token); // second player enters sight
            _ = await b.ReceiveAppMessageAsync(wait, timeout.Token); // first player enters sight

            var blocked = directory.CreateSubdirectory("321.tmp");
            byte[] toggle = [0x29, 0x2c, 0, 0, 1, 0, 0, 0, 0];
            await a.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, toggle, timeout.Token);
            // The following request on the same reliable channel runs only after the failed request.
            await a.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(1, 0, 0, 1), timeout.Token);
            var facing = (await b.ReceiveAppMessageAsync(wait, timeout.Token)).Payload;
            var movement = (await b.ReceiveAppMessageAsync(wait, timeout.Token)).Payload;
            Check.Equal((byte)0x83, facing[1]);
            Check.Equal((byte)0x81, movement[1]);
            Check.True(before.SequenceEqual(plane.ReadSave("321")!));

            var otherBefore = plane.ReadSave("322")!;
            await b.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, toggle, timeout.Token);
            _ = await b.ReceiveAppMessageAsync(wait, timeout.Token);
            Check.True(!otherBefore.SequenceEqual(plane.ReadSave("322")!));

            blocked.Delete();
            await a.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, toggle, timeout.Token);
            _ = await a.ReceiveAppMessageAsync(wait, timeout.Token);
            Check.True(!before.SequenceEqual(plane.ReadSave("321")!));
        }
        finally { directory.Delete(true); }
    }

    [Test]
    static async Task full_peer_send_window_does_not_break_same_delivery_batch()
    {
        var plane = new OfflineControlPlane();
        using var game = new OnlineGame(plane);
        var server = new NativeGatewayServer(game);
        await using var host = new NativeGatewayHost(server);
        GatewayPeerSession Enter(int port, uint client, ulong character)
        {
            var addr = new IPEndPoint(IPAddress.Loopback, port);
            var pair = NativeTransport.GenerateDhKeyPair();
            var challenge = NativeTransport.DecodeChallenge(host.ProcessDatagram(addr,
                NativeTransport.EncodeHello(pair.Public128, client, 0)).Single().Datagram);
            var secret = NativeTransport.DeriveSharedKey(pair.PrivateKey, challenge.ServerPub128);
            host.ProcessDatagram(addr, NativeTransport.EncodeProof(secret, 1, challenge.ServerSlot));
            var peer = server.Sessions[challenge.ServerSlot];
            var account = $"fault{character}";
            GatewayCharacters.Seed(plane, account, character);
            peer.AccountId = OfflineCharacters.AccountId(account);
            peer.CharacterId = character;
            peer.CharacterName = account;
            Check.True(server.Handlers.Game.Enter(peer.Player, plane.ReadSave(character.ToString())!, 60) != null);
            peer.WorldEpoch = peer.Player.SessionEpoch;
            return peer;
        }

        var slow = Enter(18001, 1, 1);
        var fast = Enter(18002, 2, 2);
        var actor = Enter(18003, 3, 3);
        var peers = server.Sessions.Values;
        // Register both by sending a movement request before saturating the first observer.
        var sender = new SafeSender(actor.PeerSlot);
        var encrypt = new NativeQuickCrypt(actor.SharedKey!);
        IReadOnlyList<(IPEndPoint Endpoint, byte[] Datagram)> Move(float x)
        {
            var request = NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs,
                NativeAppCodecs.EncodeWorldMove(x, 0, 0, 1));
            return host.ProcessDatagram(actor.RemoteEndPoint!,
                sender.Queue(request, data => encrypt.Transform(data)).Single());
        }
        Move(1);
        Check.True(peers.Contains(fast));
        Check.True(fast.SendChannel0.UnackedDatagrams().Count > 0);
        while (NativeTransport.SeqDistance(slow.SendChannel0.NextSequence, slow.SendChannel0.Base) < slow.SendChannel0.Window)
            slow.SendChannel0.Queue([1], data => slow.SendCrypt0!.Transform(data));

        var sent = Move(2);
        Check.True(sent.Any(d => d.Endpoint.Equals(fast.RemoteEndPoint) &&
            NativeTransport.OpenFrame(d.Datagram).Kind == NativeTransport.FrameData));
        Check.Equal(PeerHandshakeState.Closed, slow.HandshakeState);
        Check.Equal(PeerHandshakeState.Established, fast.HandshakeState);
        Check.True(!server.Sessions.ContainsKey(slow.PeerSlot));
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void explicit_dpk_ignores_conflicting_sibling_table_sources()
    {
        var source = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var directory = Directory.CreateTempSubdirectory("xx-catalog-fault-");
        try
        {
            var path = Path.Combine(directory.FullName, Path.GetFileName(source));
            File.Copy(source, path);
            File.WriteAllText(Path.Combine(directory.FullName, "index_list.txt"), "header\n");
            var catalog = ResourceCatalog.Read(path);
            var field = catalog.Lookup(82, 6110, 0);
            Check.Equal("ok", field.Status);
            var tables = catalog.OpenTableManager([82]);
            Check.Equal("pack", tables.Index.Source);
            var table = tables.Table(82);
            Check.True(table.ByKey.ContainsKey(6110));
            Check.True(table.Members.All(m => m.Source == "pack" && m.Location == path));

            var loose = directory.CreateSubdirectory("mb");
            File.WriteAllText(Path.Combine(loose.FullName, "index_list.txt"),
                "header\nloose\t82\tloose\t0\t1\t0\t\n");
            File.WriteAllText(Path.Combine(loose.FullName, "loose.txt"), "id\tname\n6110\tlocal\n");
            using var resources = new WorldResources(directory.FullName, ["mb", "dynamicmb", "script"]);
            var mounted = ResourceCatalog.Read(resources, "mb");
            Check.Equal("6C6F63616C", mounted.Lookup(82, 6110, 1).Matches.Single().ValueHex);
            var snapshot = WorldResourceSnapshot.Load(resources, mainIds: [82], mainCatalog: catalog);
            Check.Equal(tables.Index, snapshot.Main.Manager.Index);
            Check.Equal(table.Row(6110).Cells[1], snapshot.Main.Manager.Table(82).Row(6110).Cells[1]);
        }
        finally { directory.Delete(true); }
    }
}
