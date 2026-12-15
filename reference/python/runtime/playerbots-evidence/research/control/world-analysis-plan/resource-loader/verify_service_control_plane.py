"""Verify end-to-end offline XCLS2 -> GMS -> World PixelScript -> v11 Save -> Restart restore loop."""

import argparse
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check


def _start_trade_service(release, archive):
    argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
            "--from-config", "--service", "trade", "--configured-preload", "--offline-gameplay"]
    process = subprocess.Popen(argv, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               text=True, encoding="utf-8")
    lines = Queue()

    def collect():
        for line in process.stdout:
            lines.put(json.loads(line))
        lines.put(None)

    Thread(target=collect, daemon=True).start()

    def request(op, **fields):
        process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
        process.stdin.flush()
        reply = lines.get(timeout=20)
        check(reply is not None and reply["ok"], f"{op}: {reply}")
        return reply["result"]

    startup = lines.get(timeout=240)
    check(startup is not None and startup["state"] == "ready", f"startup failed: {startup}")
    return process, startup, request


def _run_in_isolated_pyz(release, work_dir, code):
    proc = subprocess.run(
        [*ISOLATED_PYTHON, "-X", "utf8", "-c",
         f"import sys; sys.path.insert(0, {str(release)!r});\n{code}"],
        cwd=work_dir, capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(proc.stdout)


def verify(source):
    selected = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]["trade"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with tempfile.TemporaryDirectory(prefix="control-plane-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        save_dir = root / "gsdb_saves"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "second.pyz")
        detached = archive.with_suffix(".detached")

        # Boot #1: detached trade server + isolated control plane phase 1
        proc1, startup1, req1 = _start_trade_service(release, archive)
        try:
            archive.rename(detached)
            check(not archive.exists(), "temporary archive could not be detached (boot 1)")
            scene71_id = startup1["resource_instances"][0]["scene_id"]

            phase1 = _run_in_isolated_pyz(release, root, f"""
import json
from service_control_plane import (
    OfflineControlPlane, build_gms_command_packet, encode_cls_accepted_ext,
    encode_gms_want_cls, route_cls_app_packet,
    LOGIN_OPCODE, SELECT_CHAR_OPCODE, ENTER_LINE_OPCODE, RETURN_CHAR_SELECT_OPCODE,
)
cp = OfflineControlPlane(save_dir={str(save_dir)!r})
alloc = cp.allocate_caafs(ip=0x7F000001, route_password=0x20261211, network_type=1)
want = cp.gms_want_cls(encode_gms_want_cls(701, 0x20261211))
bad_ext = cp.cls_accept_slot(b"short")
accepted = cp.cls_accept_slot(encode_cls_accepted_ext(701, 0x20261211))
login = cp.route_and_dispatch(701, build_gms_command_packet(LOGIN_OPCODE, {{"account_id": 8801}}), owner_generation=1)
sel = cp.route_and_dispatch(701, build_gms_command_packet(SELECT_CHAR_OPCODE, {{"only_id": "35465847065742781"}}), owner_generation=1)
enter = cp.route_and_dispatch(701, build_gms_command_packet(ENTER_LINE_OPCODE, {{"gzs_index": 9, "scene_id": {scene71_id}, "position_xyz": [596.922, 5.0, 631.924]}}), owner_generation=1)
gzs_routed = route_cls_app_packet(b"\\x66\\xffworld_cmd", current_gzs_index=enter["gzs_index"])
save_exit = cp.route_and_dispatch(701, build_gms_command_packet(RETURN_CHAR_SELECT_OPCODE, {{
    "gzs_index": 9, "scene_id": {scene71_id}, "position_xyz": [596.922, 5.0, 631.924],
    "total_play_time": 3600, "last_leave_time": 1700000000, "safe_atbs": {{"0": 2, "1": 70}},
}}), owner_generation=1)
print(json.dumps({{
    "alloc": alloc, "want": want, "bad_ext": bad_ext, "accepted": accepted,
    "login": login, "sel": sel, "enter": enter,
    "gzs_target": gzs_routed["target"], "save_exit": save_exit,
    "blob_hex": cp.read_v11_save("35465847065742781").hex(),
}}))
""")
            check(phase1["bad_ext"]["close_reason"] == 2 and phase1["accepted"]["accepted"]
                  and phase1["accepted"]["gms_notify_bytes"] == 6, f"CLS admission mismatch: {phase1}")
            check(phase1["gzs_target"] == "gzs:9" and phase1["save_exit"]["save"]["persisted_to_disk"],
                  f"GMS/GSDB phase 1 mismatch: {phase1}")

            # Execute real archived c_washi.c in world process #1 after ENTER_LINE
            req1("script-vm-exec", script_key="c_washi", function="SetSubMoneyTempFlag",
                 args=[scene71_id], scene_id=scene71_id)
            vm_paid = req1("script-vm-exec", script_key="c_washi", function="SubMoney",
                           args=[scene71_id, 701], scene_id=scene71_id,
                           host_state={"players": {"701": {"atbs": {"35": 60, "59": 2, "60": 9}}}})
            check(vm_paid["effects"]["money_ops"][0]["delta"] == -50
                  and vm_paid["effects"]["messages"][0]["talk_id"] == 196,
                  f"world c_washi check failed: {vm_paid}")
            req1("shutdown")
            check(proc1.wait(timeout=20) == 0, "trade boot 1 shutdown failed")
        finally:
            if proc1.poll() is None:
                proc1.kill()
            if detached.exists():
                detached.rename(archive)

        # Boot #2: fresh server process & fresh OfflineControlPlane reading persisted v11 file from disk
        proc2, _, req2 = _start_trade_service(release, archive)
        try:
            archive.rename(detached)
            check(not archive.exists(), "temporary archive could not be detached (boot 2)")

            phase2 = _run_in_isolated_pyz(release, root, f"""
import json
from service_control_plane import OfflineControlPlane
from player_save_codec import encode_player_save
cp2 = OfflineControlPlane(save_dir={str(save_dir)!r})
blob = cp2.read_v11_save("35465847065742781")
scene80_blob = encode_player_save(only_id=35465847065742782, account_id=8801, scene_id=80, gzs_index=0, position_xyz=[2456.0, 4.0, 1339.0])
print(json.dumps({{"blob_hex": blob.hex(), "scene80_hex": scene80_blob.hex()}}))
""")
            check(phase2["blob_hex"] == phase1["blob_hex"], "disk v11 save did not roundtrip identically")
            restored = req2("player-save-decode-land", blob_hex=phase2["blob_hex"],
                            fallback_scene_id=scene71_id, fallback_xyz=[100.0, 5.0, 100.0])
            check(restored["landing"]["status"] == "restored_saved_position"
                  and restored["landing"]["scene_id"] == scene71_id
                  and abs(restored["landing"]["xyz"][0] - 596.922) < 1e-3
                  and restored["landing"]["terrain_height"] == 5.0,
                  f"cross-restart scene 71 restore failed: {restored}")

            fallback = req2("player-save-decode-land", blob_hex=phase2["scene80_hex"],
                            fallback_scene_id=scene71_id, fallback_xyz=[596.922, 5.0, 631.924])
            check((fallback["landing"]["status"], fallback["landing"]["reason"])
                  == ("fallback_safe_point", "scene_not_ready"),
                  f"unready scene 80 fallback failed: {fallback}")

            req2("shutdown")
            check(proc2.wait(timeout=20) == 0, "trade boot 2 shutdown failed")
        finally:
            if proc2.poll() is None:
                proc2.kill()
            if detached.exists():
                detached.rename(archive)

    return {
        "scope": "offline_service_control_plane_e2e",
        "passed": True,
        "input_members": count,
        "release": package,
        "boot1": phase1,
        "world_c_washi_paid": vm_paid["effects"]["money_ops"],
        "boot2_restored_landing": restored["landing"],
        "boot2_unready_fallback": fallback["landing"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=False, indent=2))
