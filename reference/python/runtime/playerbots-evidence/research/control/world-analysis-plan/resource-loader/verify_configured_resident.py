"""Verify configuration-selected scene objects and queries after the archive is detached."""

import argparse
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE, TIMER_REFERENCE
from verify_configured_scenes import ENTRIES, FIXED, PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, WORLD, build_release, check
from verify_scene71_preload_refresh import REFERENCE as SCENE_REFERENCE


STARTUP_TIMER_REFERENCE = CATALOG.parent / "scene71-startup-timer-reference/reference.json"


def verify_frozen_scene71(cases):
    lines = json.loads(STARTUP_TIMER_REFERENCE.read_bytes())["lines"]
    for service, reference in lines.items():
        startup = cases[service]["startup"]
        check(startup["configuration"] == reference["entry"].split("/payload/", 1)[1]
              and startup["configured_preload"]["host_type"] == reference["host"],
              f"{service}: independently frozen configuration")
        row = next(row for row in startup["configured_preload"]["candidates"] if row["scene_id"] == 71)
        check(row["scene_row"] == reference["row"]["scene_row"]
              and row["resource_status"] == reference["result"]["status"], f"{service}: frozen scene row")
    trade = lines["trade"]["result"]
    resident = cases["trade"]["detached_instance"]
    navigation = resident["scene"]["navigation"]
    check(navigation["requests"] == trade["required_member_sequence"][:-1]
          and all(source["sha256"] == trade["members"][path]["sha256"]
                  for path, source in navigation["sources"].items())
          and set(navigation["sources"]) == set(navigation["requests"]),
          "frozen scene 71 navigation sequence and content")
    expected = trade["omit_one_member_case"]["self_owned_reader_result"]
    missing = cases["trade_missing_recttree"]["startup"]["configured_preload"]["candidates"]
    actual = next(row for row in missing if row["scene_id"] == 71)
    check((actual["resource_status"], actual["path"], actual["reason"]) ==
          (expected["status"], expected["path"], expected["reason"]), "frozen missing member branch")


def without_member(source, destination, path):
    found = False
    with tarfile.open(source, "r|gz") as incoming, tarfile.open(destination, "w:gz", compresslevel=1) as outgoing:
        for member in incoming:
            if member.name == WORLD + "resource/scn/fb_shichang/" + path:
                found = True
                continue
            with incoming.extractfile(member) as stream:
                outgoing.addfile(member, stream)
    check(found, f"missing injected input {path}")


def verify_clock(request, entries):
    def step(tick, **flags):
        reply = request("world-step", tick_ms=tick, **flags)
        check(reply["ok"], f"clock request rejected: {reply}")
        return reply["result"]

    cases = [
        step(1000), step(1039), step(1040), step(1120, stopped=True), step(1080, paused=True),
        step(1120), step(1120), step(1600, cap_sample_ms=1605), step(2606), step(2686),
    ]
    expected = [
        ("clock_initialized", 1000, 0, 0, 0), ("waiting", 1000, 0, 0, 0),
        ("advanced", 1040, 1, 1, 1), ("stopped", 1040, 0, 0, 1),
        ("advanced", 1080, 1, 0, 1), ("advanced", 1120, 1, 1, 2), ("waiting", 1120, 0, 0, 2),
        ("catchup_capped", 1605, 11, 11, 13), ("clock_resynchronized", 2646, 1, 1, 14),
        ("advanced", 2686, 1, 1, 15),
    ]
    keys = ("state", "logical_tick_ms", "logic_entries", "world_steps", "total_world_steps")
    check([tuple(case[key] for key in keys) for case in cases] == expected, "offline clock sequence differs")
    for case in cases:
        if case["world_steps"]:
            scenes = case["resident_instances"]
            check([{key: scene[key] for key in entry} for scene, entry in zip(scenes, entries, strict=True)] == entries
                  and scenes[0]["scene_id"] == 71 and scenes[0]["region_count"] == 7,
                  "clock observation does not reference the live resource instances")
        else:
            check("resident_instances" not in case, "clock reported a world observation without a step")
    check(request("status")["result"]["offline_clock"]["total_world_steps"] == 15, "status loses clock counters")
    return cases


def verify_scene_timer(request, startup, expected_areas):
    frozen = json.loads(TIMER_REFERENCE.read_bytes())
    original = frozen["timer"]
    source = startup["source"]
    check(startup["state"] == "waiting_for_clock" and startup["observation_count"] == 0
          and source["delay_steps"] == original["delay_logic_steps"]
          and source["delay_expression"] == original["delay_expression_raw"]
          and source["call_line"] == original["physical_line"]
          and source["source"]["sha256"] == frozen["archive_source"]["sha256"], "archived timer input")
    callback = startup["callback_source"]
    expected_callback = frozen["callback"]
    check(callback["state"] == "resolved" and callback["definition_line"] == expected_callback["line"]
          and source["target_function"] == expected_callback["function"]
          and {item["name"]: {"line": item["line"], "value": item["value"]}
               for item in callback["constants"].values()} == expected_callback["source_constants"],
          "archived callback inputs")
    instance_id = startup["instance_id"]
    before = request("scene-instance", instance_id=instance_id)
    check(before["ok"] and before["result"]["timer_observation"] is None,
          "instance has an observation before dispatch")
    temp_before = request("scene-temp-word", scene_id=71, slot=1)
    check(temp_before["ok"] and temp_before["result"] == {
        "scope": "offline_scene_temp_state", "instance_id": instance_id, "scene_id": 71,
        "slot": 1, "value": 0, "allocated": False,
    }, "scene temp slot must be unallocated zero before timer dispatch")
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    scene71 = next(row for row in preload if row["scene_id"] == 71)
    expected_requests = [*FIXED[:3], *(f"area/{name}" for name in scene71["dnm_request_order"]), FIXED[-1]]
    check(before["result"]["scene"]["navigation"]["requests"] == expected_requests,
          "resident instance navigation load order")
    current = request("status")["result"]["offline_scene_timer"]
    due = current["submission"]["due_tick"]
    check(due == 1000 + original["delay_logic_steps"] * 40 and current["pending_timers"] == 1, "timer deadline")
    cases = []
    for sample, options in ((due - 80, {}), (due - 1, {}), (due, {"stopped": True}),
                            (due, {"paused": True}), (due + 40, {}), (due + 80, {})):
        reply = request("world-step", tick_ms=sample, **options)
        check(reply["ok"], f"timer step rejected: {reply}")
        cases.append(reply["result"]["offline_scene_timer"])
    check([case["observation_count"] for case in cases] == [0, 0, 0, 0, 1, 1]
          and [len(case["dispatch"]) for case in cases] == [0, 0, 0, 0, 1, 0],
          "timer must wait for one non-paused logic step and fire once")
    check([case["pending_timers"] for case in cases] == [1, 1, 1, 1, 0, 0], "timer queue state")
    observation = cases[4]["observation"]
    check(observation["instance_id"] == startup["instance_id"] and observation["scene_id"] == 71
          and observation["observed_tick_ms"] == due + 40 and observation["effective_area_ids"] == expected_areas
          and observation["state_write"] == {
              "slot": 1, "value": 999, "before": 0, "after": 999,
              "setter_return": True, "allocated_before": False, "allocated_after": True,
          }
          and cases[-1]["observation"] == observation, "resident scene observation")
    temp_after = request("scene-temp-word", instance_id=instance_id, slot=1)
    check(temp_after["ok"] and temp_after["result"] == {
        "scope": "offline_scene_temp_state", "instance_id": instance_id, "scene_id": 71,
        "slot": 1, "value": 999, "allocated": True,
    }, "scene temp slot was not mutated by timer callback")
    final = request("status")["result"]["offline_scene_timer"]
    check(final["observation"] == observation and final["observation_count"] == 1
          and final["dispatch_outcome"] == "observed", "resident timer state was lost")
    after = request("scene-instance", instance_id=instance_id)
    check(after == request("scene-instance", scene_id=71)
          and after["result"] == {**before["result"], "timer_observation": observation},
          "observation did not persist on the same resource instance")
    return {"deadline_ms": due, "steps": cases, "instance_before": before["result"],
            "instance_after": after["result"]}


def run_case(release, archive, service, selected, witness, instance, *, expected_state="ready", offline_clock=False,
             scene_timer=False, after_detach=None):
    argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes", "--from-config",
            "--service", service, "--configured-preload", "--refresh-templates"]
    if offline_clock:
        argv.append("--offline-clock")
    if scene_timer:
        argv.append("--offline-scene-timer")
    detached = archive.with_suffix(".detached")
    with subprocess.Popen(argv, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(json.loads(line))
            lines.put(None)

        Thread(target=collect, daemon=True).start()

        def request(op, **fields):
            process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
            process.stdin.flush()
            return lines.get(timeout=20)

        try:
            status = lines.get(timeout=240)
            check(status is not None and status["state"] == expected_state, f"{service}: startup {status}")
            check(status["configuration"] == ENTRIES[service], f"{service}: startup configuration source")
            candidates = status["configured_preload"]["candidates"]
            check(len(candidates) == 27, f"{service}: candidate count")
            entries = status["resource_instances"]
            check([row["scene_id"] for row in entries] == selected
                  and status["ready_scenes"] == len(selected), f"{service}: selected resident instances")
            by_id = {row["scene_id"]: row["resource_status"] for row in candidates}
            if expected_state == "failed":
                check(by_id[71] == "native_missing_resource_assertion" and by_id[167] == "not_reached",
                      "required navigation failure did not stop subsequent resources")
                failure = next(row for row in candidates if row["scene_id"] == 71)
                check((failure["path"], failure["reason"]) == ("area/recttree.drt", "missing_component"),
                      "required navigation failure lost its source")
                check("offline_clock" not in status and "offline_scene_timer" not in status,
                      "failed startup exposed a clock or timer")
                check(process.wait(timeout=20) == 1, "failed startup must exit with code 1")
                return {"startup": status}
            if expected_state == "degraded":
                check(by_id[71] == "resource_load_failed" and by_id[167] == "resources_loaded",
                      "ordinary navigation failure did not continue to the next scene")
            before = request("scene-instance", scene_id=selected[0])
            archive.rename(detached)
            check(process.poll() is None and not archive.exists(), "archive still available during queries")
            after = request("scene-instance", instance_id=entries[0]["instance_id"])
            check(before == after and after["ok"], f"{service}: scene and instance IDs differ after detachment")
            check(after["result"]["scene"]["navigation"]["status"] == "loaded", f"{service}: parsed navigation")
            result = {"startup": status, "detached_instance": after["result"]}
            if 71 in selected:
                areas = request("areas", scene_id=71)
                npc = request("refresh", scene_id=71, area_id=2127, kind="npc", key=1)
                check(areas["ok"] and npc["ok"], f"{service}: retained area/refresh lookup")
                keys = instance["registration_keys"]
                entry = after["result"]
                check((entry["scene_id"], entry["scene_row_index"], entry["scene_row"]) ==
                      (keys["excel_id"], keys["internal_row_id"], keys["physical_row"]),
                      f"{service}: archived scene row and registration index")
                check(areas["result"]["effective_ids"] == instance["area_table_121"]["effective_ids"]
                      and areas["result"]["missing_area_ids"] == instance["area_table_121"]["missing_ids"],
                      f"{service}: archived area membership")
                row, = npc["result"]["records"]
                marker, = row["markers"]
                template, = row["templates"]["candidates"]
                check(marker["position"] == witness["point"]["xyz"] and row["first_line"] == witness["physical_line"]
                      and template["id"] == 7003 and template["appearance"]["id"] == 577,
                      f"{service}: detached NPC inputs differ from archived reference")
                result["scene71"] = {"areas": areas["result"], "refresh": npc["result"]}
            else:
                check(request("scene-instance", scene_id=71)["ok"] is False, f"{service}: absent scene instance")
            if offline_clock:
                check(status["offline_clock"]["logical_tick_ms"] is None, "resident clock was initialized too early")
                if service == "trade":
                    result["offline_clock"] = verify_clock(request, entries)
            if scene_timer:
                if 71 in selected:
                    result["offline_scene_timer"] = verify_scene_timer(
                        request, status["offline_scene_timer"], instance["area_table_121"]["effective_ids"])
                else:
                    reply = request("world-step", tick_ms=700_000)
                    timer = reply["result"]["offline_scene_timer"]
                    check(by_id[71] == "skipped" and timer["state"] == "scene_unavailable"
                          and timer["submission"] is None and timer["dispatch"] == []
                          and timer["observation_count"] == 0, "skipped scene scheduled an observation")
                    result["offline_scene_timer"] = timer
            if after_detach is not None:
                result["detached_queries"] = after_detach(request)
            check(request("shutdown")["ok"] and process.wait(timeout=20) == 0, f"{service}: shutdown")
            return result
        finally:
            if process.poll() is None:
                process.kill()
            if detached.exists():
                detached.rename(archive)


def verify_world_loop_and_checkpoint(release, archive, checkpoint_path):
    detached = archive.with_suffix(".detached")

    def open_session(*, restore=False):
        argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes", "--from-config",
                "--service", "trade", "--configured-preload", "--offline-clock", "--offline-scene-timer",
                "--synthetic-actors", "--actor-checkpoint", str(checkpoint_path), "--refresh-templates"]
        if restore:
            argv.append("--restore-actors")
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
            check(reply is not None and reply["ok"], f"world-loop {op}: {reply}")
            return reply["result"]

        startup = lines.get(timeout=240)
        check(startup is not None and startup["state"] == "ready", f"world-loop startup: {startup}")
        return process, startup, request

    process, startup, request = open_session()
    try:
        npc_row = request("refresh", scene_id=71, area_id=2127, kind="npc", key=1)["records"][0]
        marker_alias = npc_row["marker_alias"]
        archive.rename(detached)
        handle = request("actor.create", identity="loop-actor")
        entered = request("actor.enter", handle=handle, scene_id=71, alias=marker_alias, index=0)
        request("world-step", tick_ms=1000)
        early_sched = request("scene-player-entry-schedule", scene_id=71, identity="loop-actor", tick_ms=1000)
        check(early_sched["due_tick"] == 2000, "unexpected early entry due tick")
        early_step = request("world-step", tick_ms=2040)
        early_obs = early_step["offline_scene_timer"]["entry_observations"]
        check(len(early_obs) == 1 and early_obs[0]["state"] == "flag_not_enabled"
              and early_obs[0]["flag_read"] == 0, f"expected flag_not_enabled before timer: {early_obs}")
        timer_step = request("world-step", tick_ms=601040)
        check(timer_step["offline_scene_timer"]["observation_count"] == 1, "startup timer did not fire")
        temp_after = request("scene-temp-word", scene_id=71, slot=1)
        check(temp_after["value"] == 999 and temp_after["allocated"], "scene 71 temp slot not updated")
        late_sched = request("scene-player-entry-schedule", scene_id=71, identity="loop-actor", tick_ms=601040)
        check(late_sched["due_tick"] == 602040, "unexpected late entry due tick")
        late_step = request("world-step", tick_ms=602080)
        late_obs = late_step["offline_scene_timer"]["entry_observations"]
        check(len(late_obs) == 2 and late_obs[1]["state"] == "guards_passed"
              and late_obs[1]["flag_read"] == 999, f"expected guards_passed after timer: {late_obs}")
        saved = request("actor.save")
        verified = request("actor.verify_saved", sha256=saved["receipt"]["sha256"])
        check(verified["state"] == "confirmed", f"checkpoint verify failed: {verified}")
        encoded_save = request(
            "player-save-encode",
            handle=handle,
            only_id=35465847065742785,
            account_id=35465847065742783,
            gzs_index=9,
            total_play_time=600,
            last_leave_time=1700000000,
            safe_atbs={0: 70, 42: 500},
        )
        unloaded_save = request("player-save-encode", scene_id=80, xyz=[2400.0, 10.0, 1400.0])
        request("shutdown")
        check(process.wait(timeout=20) == 0, "world-loop session 1 shutdown")
    finally:
        if process.poll() is None:
            process.kill()
        if detached.exists():
            detached.rename(archive)

    process2, startup2, request2 = open_session(restore=True)
    try:
        check(startup2["checkpoint"]["restored_receipt"]["sha256"] == saved["receipt"]["sha256"],
              "restored checkpoint digest mismatch")
        archive.rename(detached)
        new_handle = request2("actor.activate", identity="loop-actor")
        restored = request2("actor.place_saved", handle=new_handle)
        check(restored["placement"]["scene"]["scene_id"] == 71
              and restored["placement"]["xyz"] == entered["placement"]["xyz"]
              and restored["terrain_height"] == entered["terrain_height"],
              "restored actor placement differs from pre-restart state")
        members = request2("actor.members", scene_id=71)["members"]
        check(members == [new_handle], f"unexpected restored scene 71 members: {members}")
        decoded_land = request2(
            "player-save-decode-land",
            blob_hex=encoded_save["blob_hex"],
            fallback_scene_id=71,
            fallback_xyz=entered["placement"]["xyz"],
        )
        check(decoded_land["decoded"]["stream_sha256"] == encoded_save["stream_sha256"]
              and decoded_land["decoded"]["safe_fields"]["gzs_index"] == 9
              and decoded_land["decoded"]["safe_atbs"] == {"0": 70, "42": 500}
              and decoded_land["landing"]["status"] == "restored_saved_position"
              and decoded_land["landing"]["scene_id"] == 71
              and decoded_land["landing"]["terrain_height"] == entered["terrain_height"]
              and all(abs(a - b) < 1e-4 for a, b in zip(decoded_land["landing"]["xyz"], entered["placement"]["xyz"])),
              f"v11 saved landing mismatch: {decoded_land}")
        fallback_land = request2(
            "player-save-decode-land",
            blob_hex=unloaded_save["blob_hex"],
            fallback_scene_id=71,
            fallback_xyz=entered["placement"]["xyz"],
        )
        check(fallback_land["landing"]["status"] == "fallback_safe_point"
              and fallback_land["landing"]["reason"] == "scene_not_ready"
              and fallback_land["landing"]["scene_id"] == 71,
              f"v11 fallback landing mismatch: {fallback_land}")
        request2("shutdown")
        check(process2.wait(timeout=20) == 0, "world-loop session 2 shutdown")
    finally:
        if process2.poll() is None:
            process2.kill()
        if detached.exists():
            detached.rename(archive)

    return {
        "marker_alias": marker_alias,
        "early_entry": early_obs[0],
        "temp_word_after": temp_after,
        "late_entry": late_obs[1],
        "saved_sha256": saved["receipt"]["sha256"],
        "restored_placement": restored["placement"],
        "restored_terrain_height": restored["terrain_height"],
        "v11_save_sha256": encoded_save["stream_sha256"],
        "v11_save_bytes": encoded_save["stream_bytes"],
        "v11_restored_landing": decoded_land["landing"],
        "v11_fallback_landing": fallback_land["landing"],
    }


def verify(source, *, clock_only=False, scene_timer=False):
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    routes = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]
    witness = json.loads(SCENE_REFERENCE.read_bytes())["witness"]
    instance = json.loads((CATALOG.parent / "scene71-instance-input/reference.json").read_bytes())
    trade = routes["trade"]["scene_ids_in_table_order"]
    focused = clock_only and not scene_timer
    if focused:
        preload = [row for row in preload if row["scene_id"] in trade]
    with tempfile.TemporaryDirectory(prefix="configured-resident-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None,
                                               preload_marks=[row["scene_id"] for row in preload])
        package = build_release(release, root / "second.pyz")
        results = {}
        for service in ("trade",) if focused else ENTRIES:
            results[service] = run_case(release, archive, service, routes[service]["scene_ids_in_table_order"],
                                        witness, instance, offline_clock=service == "trade" or scene_timer,
                                        scene_timer=scene_timer)
        if not focused:
            no_height, no_tree = root / "no-height.tar.gz", root / "no-tree.tar.gz"
            without_member(archive, no_height, "area/height.float")
            without_member(archive, no_tree, "area/recttree.drt")
            results["trade_missing_height"] = run_case(release, no_height, "trade", trade[1:], witness, instance,
                                                      expected_state="degraded")
            results["trade_missing_recttree"] = run_case(release, no_tree, "trade", [], witness, instance,
                                                        expected_state="failed", offline_clock=True, scene_timer=scene_timer)
        if scene_timer:
            verify_frozen_scene71(results)
            results["trade_world_loop_checkpoint"] = verify_world_loop_and_checkpoint(
                release, archive, root / "loop-actors.json",
            )
    return {"scope": "offline_configured_resident_resources", "input_members": count,
            "release": package, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--clock-only", action="store_true", help="run the detached trade-line clock acceptance only")
    parser.add_argument("--scene-timer", action="store_true", help="verify both routes and the missing-resource timer gate")
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, clock_only=args.clock_only, scene_timer=args.scene_timer),
                     ensure_ascii=False, indent=2))
