"""Verify duoqi scoring and zhenyaota tower progression against archived tables."""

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


def verify(source):
    selected = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]["trade"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with tempfile.TemporaryDirectory(prefix="gameplay-runtime-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "second.pyz")
        detached = archive.with_suffix(".detached")
        argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
                "--from-config", "--service", "trade", "--configured-preload", "--offline-gameplay"]
        with subprocess.Popen(argv, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8") as process:
            lines = Queue()

            def collect():
                for line in process.stdout:
                    lines.put(json.loads(line))
                lines.put(None)

            def request(op, **fields):
                process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
                process.stdin.flush()
                reply = lines.get(timeout=20)
                check(reply is not None and reply["ok"], f"{op}: {reply}")
                return reply["result"]

            Thread(target=collect, daemon=True).start()
            try:
                startup = lines.get(timeout=240)
                check(startup is not None and startup["state"] == "ready", f"startup failed: {startup}")
                instances = startup["resource_instances"]
                check(len(instances) >= 2, "expected at least two resident trade scenes")
                duoqi_scene = instances[0]["scene_id"]
                zyt_scene = instances[1]["scene_id"]
                archive.rename(detached)
                check(not archive.exists(), "temporary archive could not be detached")

                no_flag = request("duoqi-score-flag", scene_id=duoqi_scene, ai_group=201, area_id=3580, has_flag=False)
                check(no_flag["state"] == "no_flag_state", f"unexpected no_flag state: {no_flag}")
                a1 = request("duoqi-score-flag", scene_id=duoqi_scene, ai_group=201, area_id=3580)
                a2 = request("duoqi-score-flag", scene_id=duoqi_scene, ai_group=201, area_id=3581)
                b1 = request("duoqi-score-flag", scene_id=duoqi_scene, ai_group=202, area_id=3586)
                check((a1["score_added"], a2["score_after"], b1["score_after"]) == (40, 220, 180),
                      "duoqi score totals disagree with archived table 1693")
                slot_a = request("scene-temp-word", scene_id=duoqi_scene, slot=54)
                slot_b = request("scene-temp-word", scene_id=duoqi_scene, slot=55)
                check((slot_a["value"], slot_b["value"]) == (220, 180), "duoqi scene temp words not persisted")

                init = request("zyt-init-tower", scene_id=zyt_scene, tower_id=1, player_gids=[1001, 1002])
                check((init["floor"], init["last_floor"], init["mode_line"]) == (1, 18, 3001),
                      f"unexpected zhenyaota floor 1 from table 831/830: {init}")
                closed = request("zyt-step-floor", scene_id=zyt_scene)
                check(closed["state"] == "door_closed", "stepped floor while door was closed")
                k1 = request("zyt-record-kill", scene_id=zyt_scene, require_kills=2)
                k2 = request("zyt-record-kill", scene_id=zyt_scene, require_kills=2)
                check((k1["state"], k2["state"], k2["door"]) == ("kill_recorded", "door_opened", 1),
                      "kill counter did not open zhenyaota door")
                blocked = request("zyt-step-floor", scene_id=zyt_scene,
                                  players_status={"1001": {"life": 2, "is_dead": False},
                                                  "1002": {"life": 0, "is_dead": False}})
                check((blocked["state"], blocked["talk_id"]) == ("teammate_dead_blocked", 5823),
                      "dead/zero-life teammate did not block floor advance")
                advanced = request("zyt-step-floor", scene_id=zyt_scene,
                                   players_status={"1001": {"life": 2, "is_dead": False},
                                                   "1002": {"life": 1, "is_dead": False}})
                check((advanced["state"], advanced["floor"], advanced["floor_id"], advanced["mode_line"], advanced["door"])
                      == ("advanced_floor", 2, 2, 3002, 0), f"unexpected floor 2 result: {advanced}")
                f_slot = request("scene-temp-word", scene_id=zyt_scene, slot=2)
                m_slot = request("scene-temp-word", scene_id=zyt_scene, slot=20)
                d_slot = request("scene-temp-word", scene_id=zyt_scene, slot=18)
                check((f_slot["value"], m_slot["value"], d_slot["value"]) == (2, 3002, 0),
                      "zhenyaota temp words disagree after floor advance")
                request("shutdown")
                check(process.wait(timeout=20) == 0, "gameplay session shutdown failed")
            finally:
                if process.poll() is None:
                    process.kill()
                if detached.exists():
                    detached.rename(archive)
    return {
        "scope": "offline_gameplay_runtime",
        "passed": True,
        "input_members": count,
        "release": package,
        "duoqi": {"scene_id": duoqi_scene, "a1": a1, "a2": a2, "b1": b1, "slot_54": slot_a, "slot_55": slot_b},
        "zhenyaota": {"scene_id": zyt_scene, "init": init, "blocked": blocked, "advanced": advanced,
                      "slots": {"floor": f_slot["value"], "mode_line": m_slot["value"], "door": d_slot["value"]}},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=False, indent=2))
