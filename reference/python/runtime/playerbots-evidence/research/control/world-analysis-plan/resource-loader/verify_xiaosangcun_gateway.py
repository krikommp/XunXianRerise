"""Verify ordinary-line scene 80 admission over the packaged loopback gateway."""

import argparse
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "server-minimal"))
from cls_protocol import gzs_list_message
from decode_record import decode as decode_client_character
from verify_configured_scenes import make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check
from player_save_codec import decode_player_save, encode_player_save


def verify(source, *, saved_entry=False):
    with tempfile.TemporaryDirectory(prefix="xiaosangcun-gateway-") as tmp:
        root = Path(tmp)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        members, _, _ = make_configured_archive(source, archive, [], {}, extra_scene_folders=["fb_xiaosangcun"])
        package = build_release(release, root / "repeat.pyz")
        expected_appearance = (4, 1, 3)
        if saved_entry:
            save_dir = root / "test-saves"
            save_dir.mkdir()
            expected_appearance = (8, 17, 5)
            save = encode_player_save(
                only_id=90001, account_id=7001, character_name="网关测试甲", scene_id=80, gzs_index=1,
                position_xyz=[2456.36, 2000.0, 1339.14], total_play_time=12345, last_leave_time=1700000000,
                safe_atbs=dict(zip((0, 1, 42), expected_appearance)))
            # A structurally valid list with bytes outside the known field projection.
            raw_list = b"\x10\x4a\x00" + b"".join(b"\x12" + bytes([index]) * 140 for index in range(8)) + b"\x11"
            (save_dir / "90001.v11.bin").write_bytes(save[:-1] + raw_list + b"\xff")
            (save_dir / "90002.v11.bin").write_bytes(encode_player_save(
                only_id=90002, account_id=7002, scene_id=96, gzs_index=1))
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-gateway",
                   "--from-config", "--service", "world", "--scene-id", "80", "--initialize-scene",
                   "--spawn-xz", "2456.36", "1339.14", "--line-port", "0", "--preview-world-entry",
                   "--preview-sight-radius", "16", "--self-test", "--save-dir", "test-saves"]
        run = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=180)
        check(run.returncode == 0, f"isolated gateway failed: {run.stderr}")
        report = json.loads(run.stdout)
        check(report["line_entry"]["ticket_matches_gateway"] and report["port"] % 4 == 0,
              "line ticket did not route to the advertised 1024-bit DH gateway")
        test = report["self_test"]
        lobby = test["lobby"]
        character = decode_client_character(bytes.fromhex(lobby["character_record_hex"]))
        check(bytes.fromhex(lobby["line_list_hex"]) == gzs_list_message("opcode07")
              and lobby["character_info"]["character_id"] == 90001
              and test["selected"] == {"result_code": 0, "character_id": 90001}
              and character["character_id"] == character["identity"] == 90001
              and character["account_id"] == 7001 and character["name"] == "网关测试甲"
              and character["career"] == 3 and character["model"] == 4
              and character["atb"]["58"] == character["atb"]["59"] == 1,
              "the independent client record reader or line-list witness disagreed with lobby replies")
        scene = test["entered"]
        check(test["passed"] and scene["scene_id"] == 80 and scene["gzs_index"] == 1
              and scene["area_ids"] == [980, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23, 95, 99, 3270, 3423]
              and scene["object_count"] == 947, "scene 80 construction differs from the ordinary-line audit")
        entered = {row["character_id"]: row["xyz"] for row in scene["members"]}
        expected_height = 3.991250 if saved_entry else 3.986194
        check(set(entered) == {90001, 90002} and abs(entered[90001][1] - expected_height) < 1e-4,
              "world entry did not register the selected test characters at the archived terrain")
        if saved_entry:
            check(entered[90001][::2] == [2456.75, 1339.25]
                  and abs(entered[90002][0] - 2457.36) < 0.001 and abs(entered[90002][2] - 1340.14) < 0.001,
                  "saved position did not shift to the free slot or use the explicit fallback")
        load_data, scn_init, own_create, create_followup = map(bytes.fromhex, test["first_world_packets"])
        load_projection = decode_player_save(load_data[9:])
        check(load_data[:9] == bytes.fromhex("71c900000000000000")
              and load_projection["identity"] == {"only_id": 90001, "account_id": 7001}
              and all(abs(load_projection["safe_fields"][f"last_pos_{axis}"] - value) < 0.001
                      for axis, value in zip("xyz", entered[90001])),
              "initial AUTO load data did not belong to the selected character")
        if saved_entry:
            check(len(load_data) > 1017 and raw_list in load_data[9:]
                  and load_projection["safe_fields"]["total_play_time"] == 12345
                  and load_projection["safe_atbs"] == dict(zip(("0", "1", "42"), expected_appearance)),
                  "fragmented load data did not preserve the saved attributes and opaque records")
        member = next(item for item in scene["members"] if item["character_id"] == 90001)
        kind, sid, aid, oid, x, z, time = struct.unpack("<3sHHHffI", scn_init)
        check((kind, sid, aid, oid, time) == (b"\x71\xca\x00", 80, scene["instance_id"], member["object_auto_id"], 0)
              and abs(x - entered[90001][0]) < 1e-3 and abs(z - entered[90001][2]) < 1e-3,
              "scene init did not identify the constructed instance and player placement")
        own = own_create[1:]
        actual_id, model = struct.unpack_from("<HH", own, 1)
        px, py, pz, nav_id = struct.unpack_from("<fffQ", own, 12)
        check(len(own_create) == 112 and own_create[:2] == b"\x71\xb4"
              and actual_id == oid and (model, own[8], own[0x5C]) == expected_appearance and own[5] & 1
              and (px, pz) == (x, z) and abs(py - entered[90001][1]) < 1e-5
              and nav_id == 0xA300000000327858 and struct.unpack_from("<Q", own, 0x24)[0] == 90001
              and own[0x2C:0x4C].split(b"\0", 1)[0].decode("gbk") == "网关测试甲",
              "self-create did not identify the local object or the real navigation rectangle")
        check(create_followup == b"\x71\x85" + oid.to_bytes(2, "little") + b"\x22" + bytes(14),
              "base post-create flag did not follow the self-create and share its object ID")
        if not saved_entry:
            verify_sight(test["sight_frames"], scene["members"])
        else:
            peer_objects = [bytes.fromhex(frame) for frame in test["sight_frames"]["entered"]["90002"]]
            check(own_create in peer_objects, "nearby observer did not receive the restored appearance")
        moved = {row["character_id"]: row["xyz"] for row in test["moved"]["members"]}
        check(abs(moved[90001][0] - 2460.36) < 1e-3 and abs(moved[90001][2] - 1343.14) < 1e-3,
              "UDP movement did not update the scene member")
        check([row["character_id"] for row in test["after_leave"]["members"]] == [90002],
              "return to selection did not remove the correct member")
        saved_blob = (root / "test-saves" / "90001.v11.bin").read_bytes()
        persisted = decode_player_save(saved_blob)
        save = persisted["safe_fields"]
        check(save["scene_id"] == 80 and save["gzs_index"] == 1
              and all(abs(save[f"last_pos_{axis}"] - value) < 1e-5 for axis, value in zip("xyz", moved[90001])),
              "isolated v11 save did not retain the ordinary-line scene and moved position")
        if saved_entry:
            check(raw_list in saved_blob and persisted["safe_atbs"] == load_projection["safe_atbs"]
                  and save["total_play_time"] == 12345 and save["last_leave_time"] == 1700000000,
                  "return to selection dropped unrelated data from the existing save")
        else:
            check(persisted["safe_atbs"] == load_projection["safe_atbs"],
                  "first logout dropped the initialized character attributes")
        return {"scope": "isolated_xiaosangcun_gateway", "passed": True, "seeded_v11_saves": saved_entry, "input_members": members,
                "release": package, "gateway": report}


def verify_sight(report, members):
    frames = {stage: {int(cid): list(map(bytes.fromhex, packets)) for cid, packets in observers.items()}
              for stage, observers in report.items()}
    a, b = (row["object_auto_id"] for row in members)
    for observer, other, other_id in ((90001, 90002, b), (90002, 90001, a)):
        packets = frames["entered"][observer]
        roles = [packet for packet in packets if packet.startswith(b"\x71\xb4") and packet[6] & 1]
        check(len(roles) == 1 and struct.unpack_from("<H", roles[0], 2)[0] == other_id
              and struct.unpack_from("<Q", roles[0], 37)[0] == other,
              "observer did not receive precisely the other role on entry")
        follows = [packet for packet in packets if packet[:4] == b"\x71\x85" + other_id.to_bytes(2, "little")]
        check(follows == [b"\x71\x85" + other_id.to_bytes(2, "little") + b"\x22" + bytes(14)],
              "observer did not receive the other player's matching post-create flag")

    npcs = [packet for packet in frames["entered"][90001] if packet[:2] == b"\x71\xb4" and not packet[6] & 1]
    chen, = [packet for packet in npcs if packet[45:77].split(b"\0", 1)[0].decode("gb18030") == "陈大善人"]
    chen_id, template_id = struct.unpack_from("<HH", chen, 2)
    nx, ny, nz, npc_navigation = struct.unpack_from("<fffQ", chen, 13)
    check(len(npcs) == 12 and len(chen) == 112 and chen[9] == 1 and template_id == 6110
          and chen[37:45] == bytes(8) and npc_navigation == 0xA300000000327858
          and abs(nx - 2456.36) < 0.001 and abs(ny - 3.986194) < 0.0001 and abs(nz - 1339.14) < 0.001,
          "NPC 6110 did not retain its archive template, name, level, navigation and spawn coordinates")
    chen_flag = b"\x71\x85" + chen_id.to_bytes(2, "little") + b"\x22" + bytes(14)
    check(chen_flag in frames["entered"][90001] and chen in frames["entered"][90002],
          "initial NPC placement and flag were not synchronized to the observers")

    initial_stills = [struct.unpack("<2sHHffQBHIf", packet) for packet in frames["entered"][90001]
                      if packet.startswith(b"\x71\xbc")]
    landmark, = [row for row in initial_stills if row[2] == 4001]
    _, landmark_id, _, x, z, nav_id, status, _, climb_time, climb = landmark
    check(len(initial_stills) == 3 and len({row[1] for row in initial_stills}) == 3
          and abs(x - 2446.51) < 0.001 and abs(z - 1335.55) < 0.001
          and nav_id == 0xA280000000032783 and (status, climb_time, climb) == (0, 0, 0),
          "nearby still template 4001 did not retain its archived placement and navigation")

    del_b = b"\x71\x80" + b.to_bytes(2, "little") + b"\x02"
    del_a = b"\x71\x80" + a.to_bytes(2, "little") + b"\x02"
    del_chen = b"\x71\x80" + chen_id.to_bytes(2, "little") + b"\x02"
    del_still = b"\x71\xd0\x00" + landmark_id.to_bytes(2, "little") + b"\x02"
    check(frames["apart"][90001] == [del_b]
          and all(packet in frames["apart"][90002] for packet in (del_a, del_still, del_chen)),
          "moving apart did not remove the correct player, NPC and still")
    check(frames["returned"][90001] == [packet for packet in frames["entered"][90001]
                                          if packet[:2] in (b"\x71\xb4", b"\x71\x85")
                                          and packet[2:4] == b.to_bytes(2, "little")]
          and all(packet in frames["returned"][90002] for packet in (chen, chen_flag))
          and any(packet[:4] == b"\x71\xbc" + landmark_id.to_bytes(2, "little")
                  for packet in frames["returned"][90002]), "return did not recreate the same objects")
    check(frames["departed"][90002] == [del_a], "departing player was not removed from the remaining client's sight")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--saved-entry", action="store_true", help="seed isolated v11 landing and fallback samples")
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, saved_entry=args.saved_entry), ensure_ascii=False, indent=2))
