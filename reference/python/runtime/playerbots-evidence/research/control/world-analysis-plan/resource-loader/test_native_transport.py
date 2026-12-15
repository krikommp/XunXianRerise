"""Unit tests for pure-stdlib Xunxian native transport, cipher, channel, and wire codecs."""

import hashlib
import importlib.util
from pathlib import Path
import struct
import sys
import unittest

LOADER_DIR = Path(__file__).resolve().parent
if str(LOADER_DIR) not in sys.path:
    sys.path.insert(0, str(LOADER_DIR))

import native_transport as nt  # noqa: E402


class NativeTransportTests(unittest.TestCase):
    def test_checksum_and_frame_headers_match_golden_vectors(self):
        self.assertEqual(nt.frame_checksum(b""), 0x00)
        self.assertEqual(nt.frame_checksum(b"\x01"), 0xD7)
        self.assertEqual(nt.frame_checksum(bytes.fromhex("01020304")), 0xD2)

        # Native packed_slot(37) on channel 4 (proof) and channel 0 (data)
        self.assertEqual(nt.pack_header(nt.FRAME_PROOF, 37, 4), bytes([8, 44, 1]))
        self.assertEqual(nt.pack_header(nt.FRAME_DATA, 37, 0), bytes([6, 40, 1]))

        reject = nt.encode_reject(5, 3)
        self.assertEqual(nt.decode_reject(reject), (5, 3))
        close = nt.encode_close(12, 4)
        self.assertEqual(nt.decode_close(close), (12, 4))
        with self.assertRaises(nt.WireError):
            nt.open_frame(bytes([reject[0] ^ 1]) + reject[1:])

    def test_dh_key_exchange_hello_challenge_and_proof_roundtrip(self):
        c_priv, c_pub = nt.generate_dh_keypair()
        s_priv, s_pub = nt.generate_dh_keypair()

        hello = nt.encode_hello(c_pub, 65536, 0x12345678)
        self.assertEqual(len(hello), 144)
        self.assertEqual(hello[135:], b"\x08" + struct.pack("<II", 65536, 0x12345678))
        hello_decoded = nt.decode_hello(hello)
        self.assertEqual(hello_decoded["client_id"], 65536)
        self.assertEqual(hello_decoded["route_password"], 0x12345678)
        self.assertEqual(hello_decoded["client_pub128"], c_pub)
        original_client_hello = nt.seal_frame(b"\x81" + hello[2:])
        self.assertEqual(nt.decode_hello(original_client_hello), hello_decoded)
        with self.assertRaises(nt.WireError):
            nt.decode_hello(nt.seal_frame(b"\x41" + hello[2:]))

        challenge = nt.encode_challenge(s_pub, server_slot=0)
        self.assertEqual(len(challenge), 149)
        self.assertEqual(struct.unpack_from("<IIIH", challenge, 7), (0x7FFFFFFF, 100000, 100000, 128))
        ch_decoded = nt.decode_challenge(challenge)
        self.assertEqual(ch_decoded["server_pub128"], s_pub)
        assigned = nt.encode_challenge(s_pub, server_slot=321)
        self.assertEqual(assigned[1:7], bytes.fromhex("020000410102"))
        self.assertEqual(nt.decode_challenge(assigned)["server_slot"], 321)
        timers = nt.read_advertised_timers(challenge)
        self.assertEqual(timers, nt.AdvertisedTimers(0x7FFFFFFF, 100000, 100000))

        client_k = nt.derive_shared_key(c_priv, ch_decoded["server_pub128"])
        server_k = nt.derive_shared_key(s_priv, hello_decoded["client_pub128"])
        self.assertEqual(client_k, server_k)
        self.assertEqual(len(client_k), 128)

        proof = nt.encode_proof(nt.pad128(42), 0x1234)
        self.assertEqual(len(proof), 23)
        self.assertEqual(proof[1:7].hex(), "080400013412")
        self.assertEqual(
            proof[7:],
            hashlib.md5(b"\x34\x12\x00\x00" + hashlib.md5(nt.pad128(42)).digest()).digest(),
        )

        client_proof = nt.encode_proof(client_k, 1, peer_slot=0)
        verified = nt.verify_proof(client_proof, server_k)
        self.assertEqual(verified["counter"], 1)
        with self.assertRaises(nt.WireError):
            nt.verify_proof(client_proof, nt.pad128(99))

        proof_ack = nt.encode_proof_ack(1, peer_slot=0)
        self.assertEqual(len(proof_ack), 23)
        self.assertEqual(nt.decode_proof_ack(proof_ack)["counter"], 1)

    def test_quickcrypt_short_tail_matches_original_client_reference(self):
        key = bytes(range(128))
        tx = nt.NativeQuickCrypt(key)
        rx = nt.NativeQuickCrypt(key)
        # Frozen from server-minimal/cls_protocol.py, the original-client-tested codec.
        for plain, cipher_hex in (
            (b"abcde", "6504630261"),
            (b"123456789abc", "55623104556656695b3f6e6c"),
            (b"123456789abcdef", "606431620c513c620f53620e0c5d59"),
            (b"abcdefgh", "7d5d4d344a644f52"),
            (b"Q", "28"),
        ):
            cipher = bytes.fromhex(cipher_hex)
            self.assertEqual(tx.transform(plain), cipher)
            self.assertEqual(rx.transform(cipher, decrypt=True), plain)
            self.assertEqual(rx.snapshot(), tx.snapshot())

    def test_quickcrypt_arbitrary_lengths_and_state_snapshot(self):
        key = bytes(range(128))
        tx = nt.NativeQuickCrypt(key)
        rx = nt.NativeQuickCrypt(key)
        for length in (1, 2, 7, 8, 9, 15, 16, 17, 1017, 1025):
            plain = bytes((i * 17 + length) & 0xFF for i in range(length))
            cipher = tx.transform(plain, decrypt=False)
            self.assertEqual(len(cipher), length)
            recovered = rx.transform(cipher, decrypt=True)
            self.assertEqual(recovered, plain)

        snap = tx.snapshot()
        tx2 = nt.NativeQuickCrypt.restore(snap)
        self.assertEqual(tx.transform(b"hello-world!"), tx2.transform(b"hello-world!"))

    def test_safe_channel_fragmentation_out_of_order_duplicates_and_ack5(self):
        key = hashlib.sha256(b"k1").digest() * 4
        tx_cipher = nt.NativeQuickCrypt(key)
        rx_cipher = nt.NativeQuickCrypt(key)
        sender = nt.SafeSender(peer_slot=7, channel=0)
        receiver = nt.SafeReceiver(channel=0, local_slot=7)

        # Single message + >1017B fragmented message + packed VN2 batch
        big_payload = b"ABCD" * 600  # 2400 bytes -> 3 fragments (1017, 1017, 366)
        small_a = b"\x70\x03test-a"
        small_b = b"\x70\x05test-b"

        f_a = sender.queue(small_a, lambda p: tx_cipher.transform(p, decrypt=False))
        f_big = sender.queue(big_payload, lambda p: tx_cipher.transform(p, decrypt=False))
        f_pack = sender.queue_messages((small_a, small_b), lambda p: tx_cipher.transform(p, decrypt=False))
        self.assertEqual(len(f_a), 1)
        self.assertEqual(len(f_big), 3)
        self.assertEqual(len(f_pack), 1)

        # Deliver seq 0
        out0 = receiver.feed(f_a[0], lambda c: rx_cipher.transform(c, decrypt=True))
        self.assertEqual(out0, [small_a])

        # Out-of-order: deliver seq 3 and seq 4 before seq 1 and seq 2 -> cipher must NOT advance yet!
        rx_packets_before = rx_cipher.packets
        self.assertEqual(receiver.feed(f_big[2], lambda c: rx_cipher.transform(c, decrypt=True)), [])
        self.assertEqual(receiver.feed(f_pack[0], lambda c: rx_cipher.transform(c, decrypt=True)), [])
        self.assertEqual(rx_cipher.packets, rx_packets_before)

        ack_gap = receiver.build_ack()
        self.assertEqual((ack_gap.decoded_next, ack_gap.consumed_next, ack_gap.runs), (1, 1, (2, 2)))
        ack_wire = nt.encode_ack5(peer_slot=7, channels={0: ack_gap})
        slot, decoded_acks = nt.decode_ack5(ack_wire)
        self.assertEqual(slot, 7)
        self.assertEqual(decoded_acks[0], ack_gap)
        sender.apply_ack(decoded_acks[0])
        self.assertEqual([seq for seq, _ in sender.unacked_datagrams()], [1, 2])
        self.assertEqual(sender.retry_bytes(1), f_big[0])

        # Old duplicate (seq 0) must be ignored cleanly without touching cipher
        self.assertEqual(receiver.feed(f_a[0], lambda c: rx_cipher.transform(c, decrypt=True)), [])
        self.assertEqual(rx_cipher.packets, rx_packets_before)

        # Fill gaps seq 1 and seq 2 -> unblocks seq 1..4 in exact order
        self.assertEqual(receiver.feed(f_big[0], lambda c: rx_cipher.transform(c, decrypt=True)), [])
        delivered = receiver.feed(f_big[1], lambda c: rx_cipher.transform(c, decrypt=True))
        self.assertEqual(delivered, [big_payload, small_a, small_b])

        ack_final = receiver.build_ack()
        self.assertEqual((ack_final.decoded_next, ack_final.consumed_next, ack_final.runs), (5, 5, ()))
        retired = sender.apply_ack(ack_final)
        self.assertEqual(retired, 4)
        self.assertEqual(sender.unacked_datagrams(), [])

    def test_noop_keepalive_progression_and_plain_channel(self):
        n0 = nt.encode_noop(peer_slot=3, sent_at=1000, echoed_at=0, stage=0)
        p0 = nt.decode_noop(n0, local_slot=3)
        self.assertEqual(p0, nt.NoopFrame(3, 1000, 0, 0))
        n1 = nt.build_noop_reply(p0, peer_slot=0, now_ms=1015)
        self.assertIsNotNone(n1)
        p1 = nt.decode_noop(n1, local_slot=0)
        self.assertEqual((p1.sent_at, p1.echoed_at, p1.stage), (1015, 1000, 1))
        n2 = nt.build_noop_reply(p1, peer_slot=3, now_ms=1030)
        p2 = nt.decode_noop(n2, local_slot=3)
        self.assertEqual(p2.stage, 2)
        self.assertIsNone(nt.build_noop_reply(p2, peer_slot=0, now_ms=1040))
        self.assertGreaterEqual(nt.update_rtt(4, 1030, p1), 4)

        plain_rx = nt.PlainReceiver(channel=2, local_slot=1)
        pkt = nt.seal_frame(nt.pack_header(nt.FRAME_DATA, 1, 2) + struct.pack("<HB", 0, 0) + b"ping")
        self.assertEqual(plain_rx.feed(pkt), [b"ping"])
        self.assertTrue(plain_rx.ack_due)
        self.assertEqual(plain_rx.feed(pkt), [])  # duplicate

    def test_gms_login_decodes_native_extension_ranges_and_single_values(self):
        prefix = b"\x03\x04bot1"
        vdata = b"\x00\x02\x00\x02\x00"
        password = b"\x01\x00\x00\x08pw"
        extension_record = b"\x20\x02\x00\x23\x04\x20abcdefgh\x22\x20Z\x21"
        stream = vdata + password + extension_record + b"\x01\x05\x00\x01"
        req = nt.decode_gms_login_req(prefix + nt.encode_vn2(len(stream)) + stream)
        self.assertEqual(req["password"], "pw")
        self.assertEqual(req["extension"], b"abcdefgZ")
        self.assertTrue(req["new_version"])

        invalid = vdata + password + b"\x20\x02\x00\x23\x20\x08ab\x21"
        with self.assertRaisesRegex(nt.WireError, "invalid LOGIN extension bounds"):
            nt.decode_gms_login_req(prefix + nt.encode_vn2(len(invalid)) + invalid)
        wrong_tag = stream.replace(b"\x20\x02\x00", b"\x01\x02\x00")
        with self.assertRaisesRegex(nt.WireError, "invalid LOGIN property tag for field 2"):
            nt.decode_gms_login_req(prefix + nt.encode_vn2(len(wrong_tag)) + wrong_tag)

    def test_gms_and_world_wire_codecs_and_readback_compatibility(self):
        # Match pinned LOGIN request golden hex from server-headless-game-wire.py
        login_req = nt.encode_gms_login_req("bot1", "pw")
        self.assertEqual(
            login_req.hex(),
            "0304626f743170000200020001000008707701010000010300000104000001050000ff",
        )
        parsed_login = nt.decode_gms_login_req(login_req)
        self.assertEqual(parsed_login["account"], "bot1")
        self.assertEqual(parsed_login["password"], "pw")

        login_rep = nt.encode_gms_login_reply(1, 65536, 987654321)
        self.assertEqual(
            nt.decode_gms_login_reply(login_rep),
            {
                "result_code": 1,
                "client_id": 65536,
                "account_id": 987654321,
                "fields": {0: 1, 1: 65536, 5: 987654321},
            },
        )

        charinfo_ok = nt.encode_gms_charinfo_reply(0, 35465847065742784)
        self.assertEqual(len(charinfo_ok), 12)
        self.assertEqual(nt.decode_gms_charinfo_reply(charinfo_ok), {"result_code": 0, "character_id": 35465847065742784})

        sel_req = nt.encode_gms_select_char_req(35465847065742784)
        self.assertEqual(nt.decode_gms_select_char_req(sel_req)["character_id"], 35465847065742784)
        sel_rep = nt.encode_gms_select_char_reply(1, 35465847065742784)
        self.assertEqual(nt.decode_gms_select_char_reply(sel_rep), {"result_code": 1, "character_id": 35465847065742784})

        verify_msg = nt.encode_gms_start_verify(77)
        self.assertEqual(nt.decode_gms_start_verify(verify_msg), {"kind": 7, "transaction_id": 77})
        confirm_msg = nt.encode_gms_confirm_start_req(77)
        self.assertEqual(nt.decode_gms_confirm_start_req(confirm_msg), 77)
        start_rep = nt.encode_gms_start_result(1, queue_size=0)
        self.assertEqual(nt.decode_gms_start_result(start_rep), {"result_code": 1, "queue_size": 0, "success": True})
        self.assertEqual(nt.decode_gms_endgame_reply(nt.encode_gms_endgame_reply(True)), {"success": True})

        # Cross-verify against phase2/combat/server-headless-native-readback.py if available
        readback_path = Path(__file__).resolve().parents[4] / "phase2" / "combat" / "server-headless-native-readback.py"
        if readback_path.exists():
            spec = importlib.util.spec_from_file_location("native_readback_check", readback_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            desc_login = mod.describe_message(login_rep, 65536)
            self.assertTrue(desc_login["login_result"]["login_reply_success_observed"])
            desc_char = mod.describe_message(charinfo_ok, 65536)
            self.assertTrue(desc_char["character_info_result"]["query_reply_success"])
            desc_verify = mod.describe_message(verify_msg, 65536)
            self.assertEqual(desc_verify["startgame_verification_request"]["transaction_id"], 77)
            desc_start = mod.describe_message(start_rep, 65536)
            self.assertTrue(desc_start["startgame_result"]["reply_reports_success"])

        # World wire & routing
        routed = nt.wrap_client_route(nt.ROUTE_GMS, login_req)
        self.assertEqual(nt.unwrap_client_route(routed), (nt.ROUTE_CHANNEL_NORMAL, nt.ROUTE_GMS, login_req))

        area_id = (1 << 63) | 45
        move = nt.encode_world_move(102.5, 10.0, 204.25, area_id)
        self.assertEqual(len(move), 28)
        decoded_move = nt.decode_world_task(move)
        self.assertEqual((decoded_move["task"], decoded_move["area_id"]), (4, area_id))
        self.assertAlmostEqual(decoded_move["x"], 102.5)
        self.assertEqual(nt.decode_world_task(nt.encode_world_stop())["task"], 0)
        ret = nt.encode_world_return_to_selection(42)
        self.assertEqual(nt.decode_world_return_to_selection(ret), 42)

        chat_req = nt.encode_private_chat_req("角色乙", "你好世界")
        self.assertEqual(nt.decode_private_chat_req(chat_req), {"target": "角色乙", "text": "你好世界"})
        chat_deliv = nt.encode_private_chat_delivery("角色甲", "你好世界", vip=2)
        self.assertEqual(
            nt.decode_private_chat_delivery(chat_deliv),
            {"sender": "角色甲", "vip": 2, "text": "你好世界"},
        )


if __name__ == "__main__":
    unittest.main()
