using XunXian.Core;
using System.Security.Cryptography;
using System.Text;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;

namespace Server;

static class Phase4bTransportRuntimeTests
{
    [Test]
    static void skill_runtime_flight_pursuit_and_motion_math()
    {
        var origin = new Vec3F(0f, 0f, 0f);
        var target = new Vec3F(10f, 0f, 0f);

        var flightSpec = new FlightSpec(Speed: 2f, Interval: 1, Lifetime: 10, RedirectOnArrival: false);
        var flight = flightSpec.Start(origin, target, epoch: 100.0, frame: 5);
        Check.True(flight.Velocity.X > 0f);
        Check.True(!flight.Advance(target));
        Check.True(flight.Position.X > 0f);

        var pursuitSpec = new PursuitSpec(Speed: 3f, Interval: 1, EndOnArrival: true);
        var pursuit = new SkillPursuit(pursuitSpec, origin, epoch: 100.0, frame: 5);
        _ = pursuit.Advance(100.20, _ => new Vec3F(2f, 0f, 0f));
        var pos = pursuit.Advance(100.24, _ => null);
        Check.True(pursuit.Arrived);
        Check.Equal(2f, pos.X);

        float dist = SkillMotionMath.MethodJumpDistance(origin, new Vec3F(10f, 0f, 0f), 1.0f, 1.5f);
        Check.Equal(7.5f, dist);
        double delay = SkillMotionMath.TravelDelay(10f, 2.5f);
        Check.True(Math.Abs(delay - 0.16) < 1e-6);
    }

    [Test]
    static void control_plane_codec_and_offline_admission_fences_owners()
    {
        var alloc = ControlPlaneCodec.EncodeCaafsAlloc(corrId: 99, ip: 0x0100007F, routePassword: 0x12345678, networkType: 1);
        var decodedAlloc = ControlPlaneCodec.DecodeCaafsAlloc(alloc);
        Check.Equal(99u, decodedAlloc.CorrId);
        Check.Equal(0x12345678u, decodedAlloc.RoutePassword);

        var want = ControlPlaneCodec.EncodeGmsWantCls(clientId: 7, routePassword: 0xABCDEF01);
        var decodedWant = ControlPlaneCodec.DecodeGmsWantCls(want);
        Check.Equal(7, decodedWant.ClientId);

        var ext = ControlPlaneCodec.EncodeClsAcceptedExt(7, 0xABCDEF01);
        var decodedExt = ControlPlaneCodec.DecodeClsAcceptedExt(ext);
        Check.Equal(0xABCDEF01u, decodedExt.RoutePassword);

        var accepted = ControlPlaneCodec.EncodeClsPlayerAccepted(0, 7);
        var decodedAcc = ControlPlaneCodec.DecodeClsPlayerAccepted(accepted);
        Check.Equal((byte)0, decodedAcc.Result);
        Check.Equal(7, decodedAcc.ClientId);

        var routed = ControlPlaneCodec.RouteClsAppPacket([0x66, 0x1e, 0xAA, 0xBB]);
        Check.Equal("gms", routed.TargetKind);
        Check.Equal(2, routed.Payload.Length);

        var plane = new OfflineControlPlane();
        var a1 = plane.AllocateCaafs(ip: 1, routePassword: 0x10);
        var route1 = plane.GmsWantCls(clientId: 101, routePassword: a1.RoutePassword);
        Check.Equal(1, route1.State);

        var cls1 = plane.ClsAcceptSlot(ControlPlaneCodec.EncodeClsAcceptedExt(101, a1.RoutePassword));
        Check.True(cls1.Accepted);

        var loginPayload = Encoding.UTF8.GetBytes("{\"account_id\":555}");
        var loginPkt = new byte[3 + loginPayload.Length];
        loginPkt[0] = 0x66;
        loginPkt[1] = ControlPlaneCodec.GmsRouteIndex;
        loginPkt[2] = ControlPlaneCodec.LoginOpcode;
        loginPayload.CopyTo(loginPkt, 3);

        Check.Equal("LOGGED_IN", plane.DispatchGms(101, loginPkt, ownerGeneration: 2));

        // Second client logging in with same account_id at generation 3 fences generation 2 on client 101
        var a2 = plane.AllocateCaafs(ip: 2, routePassword: 0x20);
        plane.GmsWantCls(clientId: 102, routePassword: a2.RoutePassword);
        Check.True(plane.ClsAcceptSlot(ControlPlaneCodec.EncodeClsAcceptedExt(102, a2.RoutePassword)).Accepted);
        Check.Equal("LOGGED_IN", plane.DispatchGms(102, loginPkt, ownerGeneration: 3));

        bool fenced = false;
        try
        {
            plane.DispatchGms(101, loginPkt, ownerGeneration: 2);
        }
        catch (ControlPlaneProtocolException ex)
        {
            fenced = ex.Message.Contains("fenced", StringComparison.Ordinal);
        }
        Check.True(fenced);
    }

    [Test]
    static void native_transport_vn_codecs_dh_handshake_and_quickcrypt()
    {
        foreach (int v in new[] { 0, 1, 127, 128, 32767 })
        {
            var enc1 = NativeTransport.EncodeVn1(v);
            var (dec1, next1) = NativeTransport.DecodeVn1(enc1);
            Check.Equal(v, dec1);
            Check.Equal(enc1.Length, next1);
        }

        foreach (int v in new[] { 0, 63, 64, 16383, 16384, 0x1FFFFFFF })
        {
            var enc2 = NativeTransport.EncodeVn2(v);
            var (dec2, next2) = NativeTransport.DecodeVn2(enc2);
            Check.Equal(v, dec2);
            Check.Equal(enc2.Length, next2);
        }

        var msgs = new[] { Encoding.UTF8.GetBytes("hello"), Encoding.UTF8.GetBytes("world!") };
        var packed = NativeTransport.PackMessages(msgs);
        var unpacked = NativeTransport.UnpackMessages(packed);
        Check.Equal(2, unpacked.Count);
        Check.Equal("hello", Encoding.UTF8.GetString(unpacked[0]));
        Check.Equal("world!", Encoding.UTF8.GetString(unpacked[1]));

        var (cPriv, cPub) = NativeTransport.GenerateDhKeyPair();
        var (sPriv, sPub) = NativeTransport.GenerateDhKeyPair();
        var cShared = NativeTransport.DeriveSharedKey(cPriv, sPub);
        var sShared = NativeTransport.DeriveSharedKey(sPriv, cPub);
        Check.Equal(Convert.ToHexString(cShared), Convert.ToHexString(sShared));

        var hello = NativeTransport.EncodeHello(cPub, clientId: 42, routePassword: 99);
        var decodedHello = NativeTransport.DecodeHello(hello);
        Check.Equal(42u, decodedHello.ClientId);
        Check.Equal(99u, decodedHello.RoutePassword);

        var challenge = NativeTransport.EncodeChallenge(sPub, 3, 5000, 15000, 30000);
        var decodedChallenge = NativeTransport.DecodeChallenge(challenge);
        Check.Equal((ushort)3, decodedChallenge.ServerSlot);

        var proofBytes = NativeTransport.EncodeProof(cShared, counter: 1, peerSlot: 3);
        var verified = NativeTransport.VerifyProof(proofBytes, sShared);
        Check.Equal(3, verified.PeerSlot);
        Check.Equal((ushort)1, verified.Counter);

        var key = SHA256.HashData(cShared);
        var enc = new NativeQuickCrypt(key);
        var dec = new NativeQuickCrypt(key);
        var plain = Encoding.UTF8.GetBytes("xunxian-native-quickcrypt-payload");
        var cipher = enc.Transform(plain, decrypt: false);
        var roundTrip = dec.Transform(cipher, decrypt: true);
        Check.Equal("xunxian-native-quickcrypt-payload", Encoding.UTF8.GetString(roundTrip));
    }
}
