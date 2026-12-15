"""Unit tests for the standalone XCLS2/GMS/GSDB offline control-plane codec and state machine."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from service_control_plane import (
    ControlPlaneProtocolError,
    ENTER_LINE_OPCODE,
    LOGIN_OPCODE,
    RETURN_CHAR_SELECT_OPCODE,
    SELECT_CHAR_OPCODE,
    OfflineControlPlane,
    build_gms_command_packet,
    decode_caafs_alloc,
    decode_cls_accepted_ext,
    decode_cls_player_accepted,
    decode_gms_want_cls,
    encode_caafs_alloc,
    encode_cls_accepted_ext,
    encode_cls_player_accepted,
    encode_gms_want_cls,
    route_cls_app_packet,
)


class _FakeTerrain:
    def sample(self, x, z):
        return 5.0

    def height(self, x, z):
        return 5.0


def _fake_snapshot(ready_scenes=(71,)):
    scenes = {
        sid: SimpleNamespace(components={"height": _FakeTerrain()})
        for sid in ready_scenes
    }
    return SimpleNamespace(scenes=scenes)


class ServiceControlPlaneTests(unittest.TestCase):
    def test_native_frame_codecs_and_validation(self):
        alloc = encode_caafs_alloc(42, ip=0x7F000001, route_password=0x12345678, network_type=1)
        self.assertEqual(len(alloc), 14)
        self.assertEqual(decode_caafs_alloc(alloc), {
            "cmd": 0x03, "corr_id": 42, "ip": 0x7F000001,
            "route_password": 0x12345678, "network_type": 1,
        })
        with self.assertRaises(ControlPlaneProtocolError):
            decode_caafs_alloc(b"\x03\x00")

        want = encode_gms_want_cls(1001, 0xABCDEF01)
        self.assertEqual(len(want), 9)
        self.assertEqual(decode_gms_want_cls(want), {
            "cmd": 0x22, "client_id": 1001, "route_password": 0xABCDEF01,
        })

        ext = encode_cls_accepted_ext(1001, 0xABCDEF01)
        self.assertEqual(len(ext), 8)
        self.assertEqual(decode_cls_accepted_ext(ext), {"client_id": 1001, "route_password": 0xABCDEF01})
        with self.assertRaises(ControlPlaneProtocolError):
            decode_cls_accepted_ext(ext[:7])

        accepted = encode_cls_player_accepted(0, 1001)
        self.assertEqual(len(accepted), 6)
        self.assertEqual(decode_cls_player_accepted(accepted), {"cmd": 0x19, "result": 0, "client_id": 1001})

    def test_cls_accept_slot_all_native_rejection_reasons(self):
        cp = OfflineControlPlane()
        cp.gms_want_cls(7001, 0xCAFEBABE)

        bad_len = cp.cls_accept_slot(b"\x01\x02\x03")
        self.assertEqual((bad_len["accepted"], bad_len["close_reason"], bad_len["reason"]),
                         (False, 2, "ext_info_bad_size"))

        missing_id = cp.cls_accept_slot(encode_cls_accepted_ext(9999, 0xCAFEBABE))
        self.assertEqual((missing_id["accepted"], missing_id["close_reason"], missing_id["reason"]),
                         (False, 3, "clientid_not_exist"))

        bad_pwd = cp.cls_accept_slot(encode_cls_accepted_ext(7001, 0x11111111))
        self.assertEqual((bad_pwd["accepted"], bad_pwd["close_reason"], bad_pwd["reason"]),
                         (False, 2, "route_password_mismatch"))

        ok = cp.cls_accept_slot(encode_cls_accepted_ext(7001, 0xCAFEBABE))
        self.assertTrue(ok["accepted"])
        self.assertEqual(ok["route_state"], 2)
        self.assertEqual(decode_cls_player_accepted(bytes.fromhex(ok["gms_notify_hex"]))["client_id"], 7001)

        reaccept = cp.cls_accept_slot(encode_cls_accepted_ext(7001, 0xCAFEBABE))
        self.assertEqual((reaccept["accepted"], reaccept["close_reason"], reaccept["reason"]),
                         (False, 4, "route_state_invalid"))

    def test_xcls2_routing_rules(self):
        gms = route_cls_app_packet(b"\x66\x1e\x03hello")
        self.assertEqual((gms["forward_cmd"], gms["target"], gms["payload"]), (0xC9, "gms", b"\x03hello"))

        cur_gzs = route_cls_app_packet(b"\x67\xffping", current_gzs_index=9)
        self.assertEqual((cur_gzs["forward_cmd"], cur_gzs["target"], cur_gzs["payload"]), (0xCA, "gzs:9", b"ping"))

        explicit_gzs = route_cls_app_packet(b"\x66\x01act")
        self.assertEqual((explicit_gzs["target"], explicit_gzs["gzs_index"]), ("gzs:1", 1))

        with self.assertRaises(ControlPlaneProtocolError):
            route_cls_app_packet(b"\x66\xffno_gzs")
        with self.assertRaises(ControlPlaneProtocolError):
            route_cls_app_packet(b"\x66\x40too_high")

    def test_gms_owner_fencing_and_cross_restart_v11_restore(self):
        with tempfile.TemporaryDirectory(prefix="cp-unit-") as tmp:
            cp1 = OfflineControlPlane(save_dir=tmp)
            want_frame = encode_gms_want_cls(501, 0x55667788)
            cp1.gms_want_cls(want_frame)
            self.assertTrue(cp1.cls_accept_slot(encode_cls_accepted_ext(501, 0x55667788))["accepted"])

            # Account 42 owned by generation 2 via client 501
            res_login = cp1.route_and_dispatch(
                501, build_gms_command_packet(LOGIN_OPCODE, {"account_id": 42}), owner_generation=2,
            )
            self.assertEqual(res_login["state"], "LOGGED_IN")

            # Another client / stale generation must be fenced out
            cp1.gms_want_cls(502, 0x11223344)
            cp1.cls_accept_slot(encode_cls_accepted_ext(502, 0x11223344))
            with self.assertRaises(ControlPlaneProtocolError):
                cp1.route_and_dispatch(
                    502, build_gms_command_packet(LOGIN_OPCODE, {"account_id": 42}), owner_generation=1,
                )

            cp1.route_and_dispatch(
                501, build_gms_command_packet(SELECT_CHAR_OPCODE, {"only_id": "35465847065742781"}),
                owner_generation=2,
            )
            entered = cp1.route_and_dispatch(
                501, build_gms_command_packet(ENTER_LINE_OPCODE, {
                    "gzs_index": 9, "scene_id": 71, "position_xyz": [596.922, 5.0, 631.924],
                }), owner_generation=2,
            )
            self.assertEqual((entered["state"], entered["only_id"]), ("IN_WORLD", "35465847065742781"))

            saved = cp1.route_and_dispatch(
                501, build_gms_command_packet(RETURN_CHAR_SELECT_OPCODE, {
                    "gzs_index": 9, "scene_id": 71, "position_xyz": [596.922, 5.0, 631.924],
                    "safe_atbs": {"0": 1, "1": 70},
                }), owner_generation=2,
            )
            self.assertTrue(saved["save"]["persisted_to_disk"])

            # Simulate restart with fresh OfflineControlPlane instance
            cp2 = OfflineControlPlane(save_dir=Path(tmp))
            restored = cp2.restore_and_land(
                _fake_snapshot(ready_scenes=(71,)), "35465847065742781",
                fallback_scene_id=71, fallback_xyz=[100.0, 5.0, 100.0],
            )
            self.assertEqual(restored["landing"]["status"], "restored_saved_position")
            self.assertEqual(restored["landing"]["scene_id"], 71)

            # Fallback check when target scene is unavailable on a different server stack
            fallback = cp2.restore_and_land(
                _fake_snapshot(ready_scenes=(80,)), "35465847065742781",
                fallback_scene_id=80, fallback_xyz=[2456.0, 4.0, 1339.0],
            )
            self.assertEqual((fallback["landing"]["status"], fallback["landing"]["reason"]),
                             ("fallback_safe_point", "scene_not_ready"))


if __name__ == "__main__":
    unittest.main()
