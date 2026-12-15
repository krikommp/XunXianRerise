"""Verify constructed scene membership with real resources and the isolated release."""

import argparse
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from player_save_codec import encode_player_save
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check


SPAWN = [2456.36, 4.0, 1339.14]


def verify(source):
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    with TemporaryDirectory(prefix="xiaosangcun-scene-state-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, {},
                                              preload_marks=[row["scene_id"] for row in preload],
                                              extra_scene_folders=["fb_xiaosangcun"])
        package = build_release(release, root / "repeat.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
                   "--from-config", "--service", "world", "--configured-preload", "--on-demand-resources",
                   "--offline-first-refresh"]
        with subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8") as process:
            lines = Queue()

            def collect():
                for line in process.stdout:
                    lines.put(line)
                lines.put(None)

            def receive():
                line = lines.get(timeout=240)
                check(line is not None, "scene process terminated early")
                return json.loads(line)

            def request(op, *, success=True, **fields):
                process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
                process.stdin.flush()
                reply = receive()
                check(reply["ok"] == success, f"{op}: {reply}")
                return reply["result"] if success else reply

            Thread(target=collect, daemon=True).start()
            try:
                startup = receive()
                check(startup["state"] == "ready", "world startup failed")
                preloaded = startup["resource_instances"][0]["instance_id"]
                request("scene-state-members", instance_id=preloaded, success=False)
                loaded = request("load-scene-resources", scene_id=80, initialize=True)
                instance = loaded["instance"]["instance_id"]
                check(loaded["construction"]["area_index_ids"] ==
                      [980, 2, 3, 4, 5, 6, 19, 20, 21, 22, 23, 95, 99, 3270, 3423],
                      "scene 80 business areas differ from the original archive audit")
                initial = request("scene-refresh-objects", scene_id=80, area_id=980)
                check(len(initial["scene_objects"]) == 947, "scene 80 first refresh object count differs")
                alias = request("load-scene-resources", scene_id=81, initialize=True)["instance"]["instance_id"]
                check(alias != instance, "shared map directory reused the scene 80 instance")
                archive.rename(archive.with_suffix(".detached"))

                def state(op, **fields):
                    return request(f"scene-state-{op}", instance_id=instance, **fields)

                first = state("enter", character_id=90001, xyz=SPAWN)["player"]
                second = state("enter", character_id=90002, xyz=[2457.36, 4.0, 1340.14])["player"]
                one, two = first["member_id"], second["member_id"]
                state("enter", character_id=90001, xyz=SPAWN, success=False)
                check(first["navigation_id"] == "0xa300000000327858"
                      and abs(first["xyz"][1] - 3.986194) < 1e-4,
                      f"spawn did not match the frozen terrain and navigation witness: {first}")
                request("scene-state-enter", instance_id=alias, character_id=90003, xyz=SPAWN)
                check(state("members")["members"] == [first, second]
                      and [row["character_id"] for row in request(
                          "scene-state-members", instance_id=alias)["members"]] == [90003],
                      "character membership crossed shared map instances")

                nearby = state("nearby", member_id=one, radius=16)
                check(nearby["players"] == [second], "nearby player lookup differs")
                check(not state("nearby", member_id=one, radius=0)["players"], "radius zero found another player")
                expected_objects = [row["object_id"] for row in initial["scene_objects"]
                                    if (row["position_xz"][0] - first["xyz"][0]) ** 2
                                    + (row["position_xz"][1] - first["xyz"][2]) ** 2 <= 16 ** 2]
                check(expected_objects == [row["object_id"] for row in nearby["objects"]] and expected_objects,
                      "nearby scene objects differ from the construction snapshot")

                moved = state("move", member_id=one, xyz=[2456.6, 4.0, 1339.4])["player"]
                check(moved["xyz"] != first["xyz"] and abs(moved["xyz"][0] - 2456.6) < 1e-3,
                      "walkable move did not update the first member")
                state("move", member_id=one, xyz=[4096, 0, 0], success=False)
                check(state("members")["members"] == [moved, second], "rejected move changed membership")
                check(state("leave", member_id=two)["player"] == second
                      and not state("nearby", member_id=one, radius=16)["players"],
                      "departed member remained visible")
                state("nearby", member_id=two, radius=16, success=False)
                reentered = state("enter", character_id=90002, xyz=second["xyz"])["player"]
                check(reentered["member_id"] != two, "member ID reused after departure")
                state("leave", member_id=one)
                state("leave", member_id=reentered["member_id"])

                def saved_entry(scene_id, xyz, *, character_id=90101, account_id=7001, **fields):
                    blob = encode_player_save(only_id=90101, account_id=7001, scene_id=scene_id,
                                              gzs_index=1, position_xyz=xyz)
                    return request("scene-state-enter-saved", character_id=character_id, account_id=account_id,
                                   blob_hex=blob.hex(), **fields)

                legacy_xyz = [SPAWN[0], 2000.0, SPAWN[2]]
                wrong_account = saved_entry(80, legacy_xyz, account_id=7002, success=False)
                check(wrong_account["error"] == "SAVED_CHARACTER_IDENTITY_MISMATCH"
                      and not state("members")["members"], "foreign save registered a member")
                restored = saved_entry(80, legacy_xyz)
                player = restored["player"]
                check(restored["status"] == "restored_saved_position" and restored["instance_id"] == instance
                      and restored["saved_point"]["xyz"][1] == 2000.0
                      and player["xyz"][::2] == [2456.75, 1339.25]
                      and abs(player["xyz"][1] - 3.986194) < 0.02
                      and restored["free_point"]["cell_count_before"] == 1,
                      f"occupied save point did not advance to the next slot and sample terrain: {restored}")
                duplicate = saved_entry(81, legacy_xyz, success=False)
                check(duplicate["error"] == "SAVED_CHARACTER_ALREADY_IN_WORLD"
                      and state("members")["members"] == [player],
                      "one save registered a second member through another instance")
                state("leave", member_id=player["member_id"])
                fallback_point = {"scene_id": 80, "xyz": SPAWN}
                unavailable = saved_entry(96, SPAWN, success=False)
                unusable = saved_entry(80, [4096, 2000, 0], success=False,
                                       fallback={"scene_id": 80, "xyz": [4096, 4, 0]})
                check(unavailable["error"] == "SAVED_LANDING_UNAVAILABLE"
                      and unusable["error"] == "FALLBACK_POSITION_UNUSABLE"
                      and not state("members")["members"], "failed save admission changed scene membership")
                fallback = saved_entry(96, SPAWN, fallback=fallback_point)
                check(fallback["status"] == "fallback_safe_point" and fallback["scene_id"] == 80
                      and fallback["saved_point"]["scene_id"] == 96
                      and fallback["reason"] == "saved_scene_not_constructed",
                      "unconstructed saved scene did not use the explicit safe point")
                state("leave", member_id=fallback["player"]["member_id"])
                invalid_position = saved_entry(80, [4096, 2000, 0], fallback=fallback_point)
                check(invalid_position["status"] == "fallback_safe_point"
                      and invalid_position["reason"] == "saved_position_unusable",
                      "invalid saved coordinates did not use the explicit safe point")
                request("shutdown")
                check(process.wait(timeout=10) == 0, "scene process did not exit cleanly")
            finally:
                if process.poll() is None:
                    process.kill()
    return {"passed": True, "input_members": count, "release": package, "scene_id": 80,
            "instance_id": instance, "shared_directory_instance_id": alias, "archive_detached": True,
            "constructed_object_count": len(initial["scene_objects"]), "spawn": first, "moved": moved,
            "nearby": nearby, "departed": second, "reentered": reentered,
            "saved_admission": {"restored": restored, "fallback": fallback, "invalid_position": invalid_position}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=False, indent=2))
