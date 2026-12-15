"""End-to-end acceptance verifier for the packaged .pyz native loopback UDP gateway."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

LOADER_DIR = Path(__file__).resolve().parent
if str(LOADER_DIR) not in sys.path:
    sys.path.insert(0, str(LOADER_DIR))

from native_gateway_server import GatewayProtocolError, NativeGatewayClient, NativeGatewayServer  # noqa: E402
from verify_resource_app import ISOLATED_PYTHON, build_release, check  # noqa: E402


def verify(archive_input: Path | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="native-gateway-verify-") as tmp:
        root = Path(tmp)
        release = root / "world-resources.pyz"
        package = build_release(release, root / "repeat.pyz")
        save_dir = root / "gsdb_v11"
        save_dir.mkdir(parents=True, exist_ok=True)

        if archive_input is None:
            scene_id = 202
            synth_dir = root / "synth_world"
            (synth_dir / "resource" / "mb").mkdir(parents=True, exist_ok=True)
            (synth_dir / "resource" / "mb" / "123.txt").write_bytes(b"")
            (synth_dir / "resource" / "scn").mkdir(parents=True, exist_ok=True)
            cli_args = [*ISOLATED_PYTHON, "-X", "utf8", release.name, str(synth_dir), "serve-gateway",
                        "--scene-id", str(scene_id), "--self-test"]
        else:
            archive = archive_input.resolve(strict=True)
            scene_id = 202
            cli_args = [*ISOLATED_PYTHON, "-X", "utf8", release.name, str(archive), "serve-gateway",
                        "--from-config", "--service", "trade", "--scene-id", str(scene_id), "--self-test"]

        proc = subprocess.run(cli_args, cwd=root, capture_output=True, text=True, timeout=180)
        check(proc.returncode == 0, f"isolated pyz serve-gateway --self-test failed: {proc.stderr}")
        cli_report = json.loads(proc.stdout)
        check(cli_report.get("self_test", {}).get("passed") is True, "isolated CLI self-test did not pass")

        # Full 7-step direct loopback UDP verification with v11 disk persistence & restart restore
        terrain = lambda sid, x, z: round(12.0 + x * 0.02 + z * 0.01, 4)
        srv = NativeGatewayServer(save_dir=save_dir, terrain_lookup=terrain, default_scene_id=scene_id).start()
        try:
            alpha = srv.provision_route(
                account="accept1", account_id=5001, character_id=35465847065742781,
                character_name="验收甲", default_xyz=[50.0, 0.0, 80.0],
            )
            beta = srv.provision_route(
                account="accept2", account_id=5002, character_id=35465847065742782,
                character_name="验收乙", default_xyz=[60.0, 0.0, 90.0],
            )
            # Step 1: Reject wrong password with native close_reason 2
            with NativeGatewayClient(srv.address) as bad:
                try:
                    bad.handshake(alpha["client_id"], 0xDEADBEEF)
                except GatewayProtocolError as exc:
                    check(exc.reason_code == 2, f"expected close reason 2, got {exc.reason_code}")
                else:
                    raise AssertionError("wrong route password was not rejected")

            with NativeGatewayClient(srv.address) as ca, NativeGatewayClient(srv.address) as cb:
                # Step 2: DH handshake + NOOP
                ca.handshake(alpha["client_id"], alpha["route_password"])
                cb.handshake(beta["client_id"], beta["route_password"])
                noop_res = ca.send_noop(stage=0)
                check(noop_res.stage == 1, "NOOP stage 1 mismatch")

                # Step 3: GMS login -> charinfo -> select -> enter world
                for cli, ticket, acc in ((ca, alpha, "accept1"), (cb, beta, "accept2")):
                    check(cli.gms_login(acc, "pw")["result_code"] == 1, "LOGIN failed")
                    check(cli.gms_query_character_info()["character_id"] == ticket["character_id"], "CHARINFO mismatch")
                    check(cli.gms_select_character(ticket["character_id"])["result_code"] == 1, "SELECT mismatch")
                    check(cli.gms_enter_world()["success"], "START_GAME failed")

                # Step 4: World move + stop
                ca.world_move(75.5, 0.0, 95.25, (1 << 63) | 3)
                ca.world_stop()

                # Step 5 & 6: Cross-socket fragmented Safe channel 1 private chat (>1017B)
                big_msg = "真实UDP加密分片测试_" * 200
                cb.send_private_chat("验收甲", big_msg)
                chat_rx = ca.recv_private_chat(timeout=3.0)
                check(chat_rx["sender"] == "验收乙" and chat_rx["text"] == big_msg, "private chat mismatch")

                # Step 7a: Return to selection flushes v11 save
                check(ca.world_return_to_selection()["success"], "RETURN_TO_SELECTION failed")
        finally:
            srv.stop()

        # Step 7b: Restart gateway server and confirm v11 save restored modified coordinates
        srv2 = NativeGatewayServer(save_dir=save_dir, terrain_lookup=terrain, default_scene_id=scene_id).start()
        try:
            alpha2 = srv2.provision_route(
                account="accept1", account_id=5001, character_id=35465847065742781,
                character_name="验收甲", default_xyz=[0.0, 0.0, 0.0],
            )
            with NativeGatewayClient(srv2.address) as ca2:
                ca2.handshake(alpha2["client_id"], alpha2["route_password"])
                ca2.gms_login("accept1", "pw")
                ca2.gms_select_character(alpha2["character_id"])
                check(ca2.gms_enter_world()["success"], "restart re-enter world failed")
                snap_stub = SimpleNamespace(
                    scenes={
                        scene_id: SimpleNamespace(
                            components={
                                "height": SimpleNamespace(
                                    sample=lambda x, z: terrain(scene_id, x, z),
                                    height=lambda x, z: terrain(scene_id, x, z),
                                )
                            }
                        )
                    }
                )
                restored = srv2.control_plane.restore_and_land(
                    snap_stub,
                    alpha2["character_id"],
                )
                sf = restored["decoded"]["safe_fields"]
                check(restored["landing"]["status"] == "restored_saved_position",
                      f"unexpected landing status: {restored['landing']}")
                check(abs(sf["last_pos_x"] - 75.5) < 1e-3 and abs(sf["last_pos_z"] - 95.25) < 1e-3,
                      f"restored position mismatch: {sf}")
        finally:
            srv2.stop()

        return {
            "scope": "loopback_native_gateway_acceptance",
            "passed": True,
            "release": package,
            "cli_self_test": cli_report["self_test"],
            "restored_xyz": [sf["last_pos_x"], sf["last_pos_y"], sf["last_pos_z"]],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, help="optional server tar.gz archive path")
    report = verify(parser.parse_args().archive)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
