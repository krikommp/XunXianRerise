"""Check two timed table replacements in a detached, configured world session."""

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
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


FIXTURE = CATALOG.parent / "world-event-reference/mtime-fixture"
PLAN_REFERENCE = FIXTURE.parent / "reload-schedule/reference.json"
sys.path.insert(0, str(FIXTURE))
from verify_two_changes import two_changes


def compare_stage(request, status, stage, step):
    report = status["last_check"]
    active = report["active"]
    check((report["world_step"], report["state"], status["next_check_step"],
           active["records"], active["mtime_seconds"], active["member"]["sha256"]) ==
          (step, "unchanged" if step == 0 else "replaced", step + 1500,
           stage["rows"], stage["epoch_seconds"], stage["sha256"]), f"stage at world step {step}")
    cells = []
    for key, column, raw in ((5, 2, stage["key_5_column_2_raw"]), (22, 17, stage["key_22_column_17_raw"])):
        cell = request("world-event-cell", event_id=key, column=column)
        check((cell["raw"], cell["value"], cell["mtime_seconds"]) == (raw, int(raw), stage["epoch_seconds"]),
              f"stage {step}: key {key} column {column}")
        cells.append(cell)
    return cells


def compare_plan(request, reference, stage_index):
    ids = reference["key_order"]
    stage = reference["stages"][stage_index]
    prior = reference["stages"][stage_index - 1] if stage_index else None
    samples = {}
    for at, probes in reference["local_time_probes"].items():
        report = request("world-event-plan", event_ids=ids, at=at)
        check((report["status"], report["active_mtime_seconds"], report["previous_mtime_seconds"]) ==
              ("loaded", stage["epoch_seconds"], prior["epoch_seconds"] if prior else None), f"{at}: plan version")
        outcomes = stage["enabled_and_schedule_match_by_probe"][at]
        samples[at] = []
        for index, (entry, key, probe, expected) in enumerate(zip(report["events"], ids, probes, outcomes, strict=True)):
            example = reference["examples"][str(key)]
            current = entry["current"]
            calendar = current["calendar"]
            evaluation = calendar["evaluation"]
            switch = stage["enabled_raw_in_key_order"][index]
            check(entry["event_id"] == key and calendar["source"]["line"] == example["physical_line"]
                  and calendar["fields"] == example["raw_day_fields"]
                  and calendar["period_kind"] == example["period_kind"]
                  and calendar["step_interval_seconds"] == example["step_interval_seconds"]
                  and all(evaluation[name] == value for name, value in probe.items())
                  and current["configuration_switch"]["raw"] == switch, f"{at}: event {key} inputs")
            wanted = "disabled" if switch == "0" else ("configured_window" if expected else "outside_window")
            check(current["state"] == wanted, f"{at}: event {key} classification")
            if prior is None:
                check(entry["previous"] is None and entry["change"] is None, f"{at}: initial event {key}")
            else:
                old_switch = prior["enabled_raw_in_key_order"][index]
                check(entry["previous"]["configuration_switch"]["raw"] == old_switch
                      and entry["change"] == ("changed" if old_switch != switch else "unchanged"),
                      f"{at}: event {key} version comparison")
            samples[at].append({"event_id": key, "change": entry["change"], "state": current["state"],
                                "inside_schedule": evaluation["inside_schedule"], "timing_phase": current["timing_phase"],
                                "seconds_until_start": current["seconds_until_start"]})
    early = samples["2014-01-07T10:59:59"][ids.index(222)]
    end = samples["2014-01-07T23:00:00"][ids.index(222)]
    check(early["timing_phase"] == "before_start" and early["seconds_until_start"] == 1
          and end["timing_phase"] == "after_end", "start and end phase boundaries")
    return samples


def compare_callback_index(request, stage, *, phases=False):
    selected = [5, 518, 519, 520]
    if phases:
        selected[1:1] = [16, 222]
    operation = "world-event-phase-index" if phases else "world-event-end-index"
    report = request(operation, event_ids=selected)
    rows = report["events"]
    check(report["status"] == "loaded" and report["active_mtime_seconds"] == stage["epoch_seconds"]
          and report["tables"]["events"][0]["sha256"] == stage["sha256"],
          "end index reads the active resident table version")
    check([(row["event_id"], row["enabled_raw"]) for row in rows] ==
          [(5, stage["key_5_column_2_raw"]), *((event_id, "1") for event_id in selected[1:])],
          "end index preserves the current event enable field")
    check(all(row["registration_id"] == 1944 and row["callback_arguments"] == [row["event_id"]]
              for row in rows[-3:]), "archive activity witnesses")
    witness = report["registrations"]["1944"]
    end = witness["connections"]["end"] if phases else witness["connection"]
    check(witness["selected_numeric_row"] == 1243 and witness["module"] == "we_guild_pk"
          and end["selected"]["engine_id"] is None, "resident end-slot evidence")
    if phases:
        for row, expected in zip(rows[1:3], (("empty", None), ("positive", 1800)), strict=True):
            interval = row["step_interval"]
            connection = report["registrations"][str(row["registration_id"])]["connections"]["step"]
            check((interval["kind"], interval["interval_seconds"]) == expected
                  and connection["selected"]["flag_raw"] == "1", "resident periodic input independent of the slot flag")
    return {"mtime_seconds": report["active_mtime_seconds"], "events": rows}


def compare_notice_index(request, stage):
    report = request("world-event-notice-index", event_ids=[5, 244, 450])
    check(report["status"] == "loaded" and report["active_mtime_seconds"] == stage["epoch_seconds"]
          and report["event_table"][0]["sha256"] == stage["sha256"], "notice index active event source")
    rows = report["events"]
    check([(row["event_id"], row["enabled_raw"]) for row in rows] ==
          [(5, stage["key_5_column_2_raw"]), (244, "1"), (450, "1")], "notice index active rows")
    check(rows[1]["notices"]["begin"]["candidates"][0]["id"] == 14062
          and rows[2]["notices"]["step"]["candidates"][0]["id"] == 16072
          and rows[2]["script_parameters_raw"] == "" and "client_text" not in report,
          "notice witnesses and server data boundary")
    return {"mtime_seconds": report["active_mtime_seconds"], "events": rows}


def compare_runtime_reconcile(request, stage_index, prev_events=None):
    at = "2014-01-07T10:55:00"
    ids = [5, 22, 222]
    if stage_index == 0:
        report = request("world-event-runtime-init", event_ids=ids, at=at)
        by_id = {item["event_id"]: item for item in report["events"]}
        check(list(by_id) == ids, "runtime init preserves row order for selected IDs")
        check(by_id[5]["state"] == 0 and not by_id[5]["timers"], "stage 0: event 5 must start inactive")
        check(by_id[22]["state"] == 0 and not by_id[22]["timers"], "stage 0: event 22 outside weekday starts inactive")
        check(by_id[222]["state"] == 1 and len(by_id[222]["timers"]) == 1
              and by_id[222]["timers"][0]["delay_steps"] == 7500,
              "stage 0: event 222 must schedule 7500 steps before 11:00")
        transition = request("world-event-runtime-transition", event_id=22, state=2)
        check(transition["event"]["state"] == 2 and transition["event"]["object_id"] == by_id[22]["object_id"],
              "stage 0: failed to mark event 22 running")
        return {item["event_id"]: item for item in request("world-event-runtime-state")["events"]}

    report = request("world-event-runtime-reconcile", event_ids=ids, at=at)
    by_id = {item["event_id"]: item for item in report["events"]}
    for event_id in ids:
        check(by_id[event_id]["object_id"] == prev_events[event_id]["object_id"],
              f"stage {stage_index}: object_id changed for event {event_id}")
    check(by_id[22]["state"] == 2 and {"action": "skip_running", "object_id": by_id[22]["object_id"], "event_id": 22}
          in report["trace"], f"stage {stage_index}: running event 22 was not skipped")
    if stage_index == 1:
        check(by_id[5]["state"] == 1 and len(by_id[5]["timers"]) == 1,
              "stage 1: enabled event 5 must transition to waiting with a timer")
    else:
        check(by_id[5]["state"] == 0 and not by_id[5]["timers"],
              "stage 2: disabled event 5 must return to inactive")
        ended = request("world-event-runtime-transition", event_id=22, state=3)
        check(ended["event"]["state"] == 3, "stage 2: could not finish running event 22")
        post = request("world-event-runtime-reconcile", event_ids=ids, at=at)
        post_22 = next(item for item in post["events"] if item["event_id"] == 22)
        check(post_22["object_id"] == by_id[22]["object_id"] and post_22["state"] == 0,
              "stage 2: finished event 22 did not re-enter first-pass reconciliation")
    check(by_id[222]["state"] == 1 and len(by_id[222]["timers"]) == 1
          and by_id[222]["timers"][0]["handle_id"] != prev_events[222]["timers"][0]["handle_id"],
          f"stage {stage_index}: event 222 did not replace timer handle")
    return by_id


def resident(release, archive, fixture, stages, plan_reference=None, *,
             end_index=False, phase_index=False, notice_index=False, runtime_reconcile=False):
    command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes", "--from-config",
               "--service", "trade", "--configured-preload", "--offline-clock", "--offline-event-watch",
               str(fixture.member)]
    with subprocess.Popen(command, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        def receive(timeout=20):
            line = lines.get(timeout=timeout)
            check(line is not None, "resident event watch closed early")
            return json.loads(line)

        def request(op, **fields):
            process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
            process.stdin.flush()
            reply = receive()
            check(reply["ok"], f"{op}: {reply}")
            return reply["result"]

        Thread(target=collect, daemon=True).start()
        try:
            startup = receive(240)
            check(startup["state"] == "ready" and startup["ready_scenes"] == 6, "trade startup")
            archive.rename(archive.with_suffix(".detached"))
            check(not archive.exists() and process.poll() is None, "temporary input was not detached")
            tick = 1000
            check(request("world-step", tick_ms=tick)["state"] == "clock_initialized", "first clock sample")
            initial = request("status")["offline_event_watch"]
            receipts = [{**initial, "verified_cells": compare_stage(request, initial, stages[0], 0)}]
            if plan_reference is not None:
                receipts[0]["verified_plan"] = compare_plan(request, plan_reference, 0)
            if end_index:
                receipts[0]["verified_end_index"] = compare_callback_index(request, stages[0])
            if phase_index:
                receipts[0]["verified_phase_index"] = compare_callback_index(request, stages[0], phases=True)
            if notice_index:
                receipts[0]["verified_notice_index"] = compare_notice_index(request, stages[0])
            runtime_prev = None
            if runtime_reconcile:
                runtime_prev = compare_runtime_reconcile(request, 0)
                receipts[0]["verified_runtime_reconcile"] = runtime_prev
            for index, (step, stage) in enumerate(zip((1500, 3000), stages[1:], strict=True), 1):
                fixture.apply_next()
                total = step - 1500
                while total + 1 < step:
                    chunk = min(11, step - 1 - total)
                    tick += chunk * 40
                    reply = request("world-step", tick_ms=tick)
                    total += chunk
                    check(reply["total_world_steps"] == total and "event_table_check" not in reply,
                          "event table check ran before the deadline")
                old = request("world-event-cell", event_id=5, column=2)
                check(old["raw"] != stage["key_5_column_2_raw"], "new data became visible before the deadline")

                tick += 40
                paused = request("world-step", tick_ms=tick, paused=True)
                stopped = request("world-step", tick_ms=tick + 40, stopped=True)
                for gate in (paused, stopped):
                    check(gate["total_world_steps"] == step - 1 and "event_table_check" not in gate,
                          "paused or stopped clock polled the event table")
                tick += 40
                reply = request("world-step", tick_ms=tick)
                check(reply["total_world_steps"] == step and "event_table_check" in reply, "event table deadline missing")
                status = request("status")["offline_event_watch"]
                check(status["last_check"] == reply["event_table_check"] and status["checks"] == len(receipts) + 1,
                      "event table acknowledgement")
                receipts.append({**status, "verified_cells": compare_stage(request, status, stage, step)})
                if plan_reference is not None:
                    receipts[-1]["verified_plan"] = compare_plan(request, plan_reference, index)
                if end_index:
                    receipts[-1]["verified_end_index"] = compare_callback_index(request, stage)
                if phase_index:
                    receipts[-1]["verified_phase_index"] = compare_callback_index(request, stage, phases=True)
                if notice_index:
                    receipts[-1]["verified_notice_index"] = compare_notice_index(request, stage)
                if runtime_reconcile:
                    runtime_prev = compare_runtime_reconcile(request, index, runtime_prev)
                    receipts[-1]["verified_runtime_reconcile"] = runtime_prev
            check(request("shutdown")["state"] == "stopped" and process.wait(timeout=20) == 0, "resident shutdown")
            return {"scene_count": startup["ready_scenes"], "checks_after_detachment": receipts}
        finally:
            if process.poll() is None:
                process.kill()


def verify(source, *, plan=False, end_index=False, phase_index=False, notice_index=False, runtime_reconcile=False):
    stages = json.loads((FIXTURE / "two-changes.json").read_bytes())["stages"]
    selected = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]["trade"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with two_changes(source) as fixture, tempfile.TemporaryDirectory(prefix="resident-event-watch-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "second.pyz")
        plan_reference = json.loads(PLAN_REFERENCE.read_bytes()) if plan else None
        result = resident(release, archive, fixture, stages, plan_reference,
                          end_index=end_index, phase_index=phase_index, notice_index=notice_index,
                          runtime_reconcile=runtime_reconcile)
    return {"scope": "offline_resident_event_watch", "input_members": count, "release": package, **result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--plan", action="store_true", help="also compare calendar plans across the three table versions")
    parser.add_argument("--end-index", action="store_true", help="also compare end-script inputs across the resident table versions")
    parser.add_argument("--phase-index", action="store_true", help="also compare all type-3 callback inputs across table versions")
    parser.add_argument("--notice-index", action="store_true", help="also compare notice inputs across table versions")
    parser.add_argument("--runtime-reconcile", action="store_true", help="reconcile resident world-event runtime objects across reloads")
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, plan=args.plan, end_index=args.end_index, phase_index=args.phase_index,
                            notice_index=args.notice_index, runtime_reconcile=args.runtime_reconcile),
                     ensure_ascii=False, indent=2))
