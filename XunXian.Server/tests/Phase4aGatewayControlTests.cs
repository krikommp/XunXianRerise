using System.Numerics;
using System.Text;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;

namespace Server;

static class Phase4aGatewayControlTests
{
    [Test]
    static void service_static_inputs_parses_ini_and_org_schema()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase4a-ctrl-");
        try
        {
            var iniDir = Directory.CreateDirectory(Path.Combine(dir.FullName, "runtime", "all"));
            var binDir = Directory.CreateDirectory(Path.Combine(dir.FullName, "bin"));
            File.WriteAllText(Path.Combine(iniDir.FullName, "xxsrv.ini"),
                "[localsrv]\nenabled = true\n[dbi]\nenabled = no\n[stubs]\nglogger_count = 4\nsecret = ignore_me\n",
                new UTF8Encoding(false));

            File.WriteAllText(Path.Combine(binDir.FullName, "org-schema.json"), """
                {
                  "1": { "name": "OrgId", "kind": "scalar", "width": 4 },
                  "2": { "name": "Members", "kind": "list", "unit": "Member", "unit_size": 16, "key_offset": 0, "key_width": 8, "unit_members": [["id", 0], ["rank", 8]] }
                }
                """, new UTF8Encoding(false));

            var report = ServiceStaticInputs.LoadAll(dir.FullName, "backend", "org");
            Check.Equal("declared", report.Backend!.DeclaredOptions["localsrv.enabled"].Status);
            Check.Equal(true, (bool)report.Backend.DeclaredOptions["localsrv.enabled"].Value!);
            Check.Equal(false, (bool)report.Backend.DeclaredOptions["dbi.enabled"].Value!);
            Check.Equal(4L, (long)report.Backend.DeclaredOptions["stubs.glogger_count"].Value!);
            Check.Equal("absent", report.Backend.DeclaredOptions["dbi.nodb"].Status);

            Check.Equal(2, report.Org!.Fields.Count);
            Check.Equal("Members", report.Org.Field(2).Name);
            Check.Equal(16, report.Org.Field(2).UnitSize);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void line_protocol_encodes_exchange_proof_ticket_and_data_frames()
    {
        var pub = LineProtocol.Pad128(new BigInteger(42));
        Check.Equal(128, pub.Length);
        Check.Equal((byte)42, pub[127]);

        var reply = LineProtocol.ExchangeReply(pub);
        Check.Equal(149, reply.Length);
        Check.Equal("CA020000000002FFFFFF7FA0860100A086010080000000", Convert.ToHexString(reply.AsSpan(0, 23)));
        Check.Equal(LineProtocol.Checksum(reply.AsSpan(1)), reply[0]);

        var proof = LineProtocol.ProofFrame(pub, 7);
        Check.Equal(23, proof.Length);
        Check.Equal(LineProtocol.Checksum(proof.AsSpan(1)), proof[0]);

        var ack = LineProtocol.ProofAck([0x04, 0x00], 7, new byte[16]);
        Check.Equal(23, ack.Length);
        Check.Equal("AA08040002070000000000000000000000000000000000", Convert.ToHexString(ack));

        var ticket = LineProtocol.TicketPlain(1001, "127.0.0.1", 3100);
        Check.Equal(16, ticket.Length);
        Check.Equal((byte)0x5d, ticket[0]);
        Check.Equal("5D1C0C7F00000100000000E903000000", Convert.ToHexString(ticket));
        Check.Equal("5B06332E352E323000000000000000000000000000000000000000000000000000" +
            "00420000000000424F322043414146533200000000000000000000000000000000000000000000",
            Convert.ToHexString(LineProtocol.EncodeVersionProbe(LineProtocol.LocalVersion)));

        var df = LineProtocol.DataFrame(new byte[16], [0x04, 0x00], 1);
        Check.Equal(23, df.Length);
        var dack = LineProtocol.DataAck(df);
        Check.Equal(10, dack.Length);
    }
}
