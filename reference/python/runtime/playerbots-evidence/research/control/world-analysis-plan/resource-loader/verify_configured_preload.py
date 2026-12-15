"""Check the configured startup scene loader against all frozen preload rows."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, FIXED, PAYLOAD, PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, WORLD, build_release, check

REFERENCE = CATALOG.parent / "preload-line-routing/reference.json"
SCRIPTS_REFERENCE = CATALOG.parent / "preload-script-references"
TIMER_REFERENCE = CATALOG.parent / "scene71-timer-reference/reference.json"
ENTRY_REFERENCE = CATALOG.parent / "scene71-submoney-reference/reference.json"
DISPATCH_RESULTS = {
    "missing_connection": ([], False, False),
    "negative_slot": ([], False, False),
    "missing_context": ([], False, False),
    "prepare_negative": ([("prepare", -2)], True, False),
    "prepare_positive": ([("prepare", 1)], True, False),
    "first_argument_error": ([("prepare", 0), ("set_argument", -1)], False, False),
    "second_argument_error": ([("prepare", 0), ("set_argument", 0), ("set_argument", 1)], False, False),
    "execute_error_before_entry": ([("prepare", 0), ("set_argument", 0), ("set_argument", 0), ("execute", 2)], False, False),
    "execute_error_after_entry": ([("prepare", 0), ("set_argument", 0), ("set_argument", 0), ("execute", 2)], False, True),
    "success": ([("prepare", 0), ("set_argument", 0), ("set_argument", 0), ("execute", 0)], True, True),
}


def compare(report, reference, nav_by_id, members, service, hashes):
    expected_host = reference["launches"][service]
    configuration = report["configuration"]
    check(PAYLOAD + configuration["entry"] == expected_host["entry"]
          and configuration["files"] == expected_host["active_config_paths"]
          and hashes[ENTRIES[service]] == expected_host["entry_sha256"], f"{service}: config source")
    host = report["host_type"]
    check(host["status"] == "known" and host["value"] == expected_host["host_service_type"]
          and report["status"] == "resources_loaded", f"{service}: host type")
    table, = report["scene_table_members"]
    expected_table = reference["table_123"]
    check(table["path"] == expected_table["member"]
          and all(table[field] == expected_table[field] for field in ("root_block", "size_bytes", "sha256")),
          f"{service}: scene table")
    expected_route = reference["routes_if_blank_is_zero"][service]
    selected, skipped, mesh_requests = [], [], 0
    for candidate, expected in zip(report["candidates"], reference["preload_candidates_in_table_order"], strict=True):
        scene_id = expected["scene_id"]
        where = f"{service} scene {scene_id}"
        raw = expected["column_37_raw"]
        check((candidate["scene_row"], candidate["scene_id"], candidate["scene_type"], candidate["directory"],
               candidate["required_host_type_raw"], candidate["required_host_type"], candidate["host_column_status"]) ==
              (expected["physical_line"], scene_id, expected["scene_type"], expected["directory"],
               raw, int(raw or "0"), "read" if raw else "empty_cell"), f"{where}: candidate row")
        resource = candidate["resource_load"]
        if scene_id not in expected_route["scene_ids_in_table_order"]:
            check(candidate["native_route"] == "skipped_host_type" and resource == {"status": "skipped"},
                  f"{where}: skipped route must have no scene reads")
            skipped.append(scene_id)
            continue
        check(candidate["native_route"] == "eligible_for_construction" and resource["status"] == "resources_loaded",
              f"{where}: selected route")
        ordered = [*FIXED[:3], *(f"area/{name}" for name in nav_by_id[scene_id]["dnm_request_order"]), FIXED[-1]]
        check(resource["navigation_requests"] == ordered
              and [attempt["path"] for attempt in resource["attempts"]] == [*ordered, "mark.xml"],
              f"{where}: read order")
        for attempt in resource["attempts"]:
            source = attempt["source"]
            wanted = members[WORLD + f"resource/scn/{expected['directory']}/{attempt['path']}"]
            check((source["size_bytes"], source["sha256"]) == wanted, f"{where}: source {attempt['path']}")
        mark = resource["attempts"][-1]["source"]
        check(all(mark[field] == wanted for field, wanted in expected["mark"]["source"].items()),
              f"{where}: independent mark source")
        selected.append(scene_id)
        mesh_requests += expected["navigation"]["dnm_requests"]
    check(selected == expected_route["scene_ids_in_table_order"] and mesh_requests == expected_route["dnm_requests"]
          and not expected_route["missing_mark"] and not expected_route["missing_navigation"],
          f"{service}: total selected and missing inputs")
    return {"selected_ids": selected, "skipped_ids": skipped, "dnm_requests": mesh_requests, "report": report}


def _compare_scripts(projection, role, script_reference):
    check(projection["state"] == "collected" and not projection.get("source_errors"), f"{role}: script resource state")
    check([scene["scene_id"] for scene in projection["scenes"]] == script_reference["preload_scene_ids"][role],
          f"{role}: script scene order")
    for table in projection["table_sources"].values():
        member, = table
        wanted = script_reference["tables"][member["path"]]
        check(all(member[field] == value for field, value in wanted.items()), f"{role}: script table origin")
    server = projection["server_request"]
    check((server["connection_key"], server["slot"], server["phase"], server["arguments"], server["state"]) ==
          ("s_Server", 14, "after_preload", [], "static_candidate"), f"{role}: post-preload server request")
    rows = []
    for scene in projection["scenes"]:
        scene_id = scene["scene_id"]
        check(scene["area_state"] == "collected", f"{role} scene {scene_id}: area order")
        requests = [("scene", scene_id, scene["scene_request"]),
                    *(("area", item["area_id"], item) for item in scene["area_requests"])]
        for kind, row_id, request in requests:
            where = f"{role} scene {scene_id} {kind} {row_id}"
            slot = 25 if kind == "scene" else 7
            source = request["source"]
            check(request["slot"] == slot and source["column"] == (31 if kind == "scene" else 2), f"{where}: field and slot")
            check(request["phase"] == ("after_scene_weather" if kind == "scene" else "after_area_initial_refresh"),
                  f"{where}: request phase")
            module = request.get("connection_key")
            binding = f"{slot}:{module}" if module is not None else None
            rows.append([role, scene_id, kind, row_id, source["line"], source["raw"], binding])
            if binding is None:
                check(request["state"] == "no_module", f"{where}: empty module {request['state']} {source['raw']!r}")
                continue
            wanted_arg = "scene_table_id" if kind == "scene" else "area_id"
            check(request["arguments"] == [{"name": "scene_auto_id", "value": None},
                                           {"name": wanted_arg, "value": row_id}], f"{where}: callback arguments")
            expected = script_reference["bindings"][binding]
            check(request["declaration"] == expected["declaration"]
                  and request["registration_column"] == expected["registration_column"]
                  and request["player_argument_raw"] == expected["player_argument_raw"], f"{where}: registration metadata")
            check(all(value is None for value in request["engine"].values()), f"{where}: engine observation scope")
            selected, wanted = request["selected_registration"], expected["first_registration"]
            if wanted is None:
                check(selected is None and request["state"] == "registration_missing", f"{where}: missing registration")
            else:
                check((selected["line"], selected["row_key"], selected["script_key"], selected["flag_raw"]) ==
                      (wanted["line"], wanted["row_key"], wanted["module"], wanted["flag_raw"])
                      and request["registration_matches"] == 1 + len(expected["additional_registration_rows"]),
                      f"{where}: first registration")
                if wanted["flag_raw"] == "0":
                    check(request["state"] == "disabled", f"{where}: disabled slot")
                if wanted["flag_raw"] == "1" and expected["unique_direct_definition"]:
                    check(request["state"] == "static_candidate", f"{where}: enabled direct definition {request['state']}")
            for actual, frozen in zip(request["source_files"], expected["source_members"], strict=True):
                fields = ("path", "root_block", "size_bytes", "sha256")
                check(all(actual[field] == frozen[field] for field in fields)
                      and actual["source"] == ("pack" if frozen["origin"] == "package" else "disk"),
                      f"{where}: script member origin")
                if selected is not None:
                    observed = [definition["line"] for item in request["sources"] if item["path"] == frozen["path"]
                                for definition in item["matching_definitions"] if definition["path"] == frozen["path"]]
                    wanted_lines = [symbol["line"] for symbol in frozen["direct_symbols"]
                                    if symbol["definition"] and symbol["signature_matches"]]
                    check(observed == wanted_lines, f"{where}: direct definition lines {observed!r} vs {wanted_lines!r}")
    return rows


def _compare_dispatch(report, role, frozen_rows, script_reference):
    fixture = report["script_dispatch_fixture"]
    check(fixture["scope"] == "synthetic_startup_script_dispatch" and fixture["state"] == "replayed",
          f"{role}: fixture execution scope")
    rows = {}
    for _, scene_id, kind, row_id, _, _, binding in frozen_rows:
        rows.setdefault(scene_id, []).append((kind, row_id, binding))
    expected = []
    enabled = []
    next_id = 901

    def request(slot, binding, arguments):
        key = binding.split(":", 1)[1]
        expected.append(("script_request", slot, key, arguments))
        registration = script_reference["bindings"][binding]["first_registration"]
        enabled.append(registration is not None and registration["flag_raw"] == "1")

    for candidate in report["candidates"]:
        scene_id = candidate["scene_id"]
        if scene_id not in rows:
            expected.append(("candidate_skipped", scene_id, None, None))
            continue
        auto_id = next_id
        next_id += 1
        expected.extend((stage, scene_id, auto_id, None) for stage in ("scene_id_indexed", "resources_ready"))
        for kind, row_id, binding in rows[scene_id]:
            if kind == "scene":
                if binding is not None:
                    request(25, binding, [auto_id, row_id])
                expected.append(("scene_base_built", scene_id, auto_id, None))
                continue
            expected.extend((stage, scene_id, auto_id, row_id)
                            for stage in ("area_id_indexed", "first_refresh_returned"))
            if binding is not None:
                request(7, binding, [auto_id, row_id])
            expected.append(("area_list_appended", scene_id, auto_id, row_id))
        expected.extend((stage, scene_id, auto_id, None) for stage in
                        ("manager_assigned", "scene_list_appended", "scene_group_appended", "scene_load_success"))
    expected.extend([("preload_returned", None, None, None), ("script_request", 14, "s_Server", []),
                     ("startup_continued", None, None, None)])
    enabled.append(True)
    check([case["case"] for case in fixture["cases"]] == list(DISPATCH_RESULTS), f"{role}: engine matrix")
    for case in fixture["cases"]:
        name = case["case"]
        observed, callbacks = [], []
        for event in case["events"]:
            kind = event["event"]
            if kind == "script_request":
                observed.append((kind, event["slot"], event["connection_key"], event["arguments"]))
                callbacks.append(event)
            else:
                observed.append((kind, event.get("scene_table_id"), event.get("fixture_scene_auto_id"), event.get("area_id")))
        check(observed == expected, f"{role} {name}: request and attachment timeline")
        for callback, is_enabled in zip(callbacks, enabled, strict=True):
            where = f"{role} {name} {callback['connection_key']}"
            stages, returned, entered = DISPATCH_RESULTS[name] if is_enabled else ([], False, False)
            if is_enabled and not callback["arguments"]:
                if name in ("first_argument_error", "second_argument_error"):
                    stages, returned, entered = [("prepare", 0), ("execute", 0)], True, True
                else:
                    stages = [stage for stage in stages if stage[0] != "set_argument"]
            calls = callback["engine_calls"]
            check([(call["stage"], call["return"]) for call in calls] == stages
                  and callback["wrapper_return"] is returned
                  and callback["fixture_body_entered"] is entered, f"{where}: engine returns and entry")
            for call in calls:
                if call["stage"] == "prepare":
                    check(call["function_id"] == 0, f"{where}: injected function ID")
                elif call["stage"] == "set_argument":
                    check(call["value"] == callback["arguments"][call["index"]], f"{where}: engine argument")
                else:
                    check(call["mode"] == 4, f"{where}: execute mode")
    return {"cases": len(fixture["cases"]), "verified_enabled_receipts": sum(enabled) * len(fixture["cases"])}


def _compare_compiled_area(report, role):
    fixture = report["compiled_area_callback_fixture"]
    check(fixture["scope"] == "local_compiled_area_callback_fixture", f"{role}: compiled fixture scope")
    if role == "trade":
        check(fixture["state"] == "area_request_unavailable" and fixture["cases"] == [],
              "trade: ordinary-line callback is outside the selected scenes")
        return {"cases": 0, "body_entries": 0}
    expected = {
        "enabled": ("compiled", "found", 2, 0,
                    [("prepare", 0), ("set_argument", 0), ("set_argument", 0), ("execute", 0)], True, [[901, 2124]]),
        "syntax_error": ("syntax_error", "skipped_compile_failed", None, -1, [], False, []),
        "arity_mismatch": ("compiled", "arity_mismatch", 1, -1, [], False, []),
        "prepare_rejected": ("compiled", "found", 2, 0, [("prepare", -2)], True, []),
    }
    check(fixture["state"] == "replayed" and [case["case"] for case in fixture["cases"]] == list(expected),
          "world: compiled area matrix")
    timeline = None
    body_entries = 0
    for case in fixture["cases"]:
        events = case["events"]
        name = case["case"]
        matches = [(index, event) for index, event in enumerate(events) if "compiled_callback" in event]
        (index, event), = matches
        check((event["slot"], event["connection_key"], event["arguments"], event["archive_binding_state"]) ==
              (7, "a_xx_kill_ogre", [901, 2124], "static_candidate"), f"{name}: compiled request input")
        check(events[index - 1]["event"] == "first_refresh_returned"
              and events[index + 1]["event"] == "area_list_appended"
              and events[index - 1]["area_id"] == events[index + 1]["area_id"] == 2124,
              f"{name}: region continuation")
        receipt = event["compiled_callback"]
        observed = (receipt["compilation"]["status"], receipt["lookup"]["status"], receipt["lookup"]["arity"],
                    receipt["slot_read"], [(call["stage"], call["return"]) for call in receipt["engine_calls"]],
                    receipt["wrapper_return"], receipt["received_arguments"])
        check(observed == expected[name] and receipt["body_entered"] == bool(receipt["received_arguments"]),
              f"{name}: compiled callback receipt")
        for call in receipt["engine_calls"]:
            if call["stage"] == "set_argument":
                check(call["value"] == event["arguments"][call["index"]], f"{name}: argument transport")
        sequence = [row["event"] for row in events]
        if timeline is None:
            timeline = sequence
        check(sequence == timeline and sequence[-3:] == ["preload_returned", "script_request", "startup_continued"]
              and events[-2]["slot"] == 14, f"{name}: startup continuation")
        body_entries += receipt["body_entered"]
    return {"cases": len(fixture["cases"]), "body_entries": body_entries}


def _compare_scene_timer(report, role):
    fixture, source = report["scene_timer_fixture"], report["scene_timer_input"]
    check(fixture["scope"] == "synthetic_scene_startup_timer", f"{role}: timer scope")
    if role == "world":
        check(source["state"] == fixture["state"] == "scene_request_unavailable" and not fixture["cases"],
              "world: scene 71 outside the configured route")
        return {"cases": 0, "calls": 0}
    frozen = json.loads(TIMER_REFERENCE.read_bytes())
    timer = frozen["timer"]
    check(source["state"] == "resolved" and fixture["state"] == "replayed", "trade: timer input")
    check((source["connection_key"], source["slot"], source["source_path"], source["call_line"],
           source["target_module_argument"], source["target_module"], source["target_function"],
           source["delay_expression"], source["delay_steps"], source["target_parameter_count"],
           source["callback_argument"], source["target_definition_line"]) ==
          ("c_washi", 25, frozen["archive_source"]["member"], timer["physical_line"], None,
           timer["module_argument"]["resolved_in_original_context"], timer["target_function"],
           timer["delay_expression_raw"], timer["delay_logic_steps"], timer["callback_integer_argument_count"],
           "scene_auto_id", frozen["callback"]["line"]), "trade: source-derived timer call")
    for field in ("root_block", "size_bytes", "sha256"):
        check(source["source"][field] == frozen["archive_source"][field], f"trade: {field} script origin")
    check(fixture["fixture_logic_step_ms"] == 40 and fixture["fixture_scene_auto_id"] == 901,
          "trade: fixture step and instance")
    declaration = f"void {timer['target_function']}(int)"
    check(source["target_declaration"] == declaration, "trade: callback declaration")
    expected = {"accepted": (1000, 601000, "called"), "enqueue_rejected": (1000, 601000, None),
                "missing_module": (1000, 601000, "missing_module"),
                "missing_declaration": (1000, 601000, "missing_declaration"),
                "tick_wrap": (0xfffffff0, 599984, "called")}
    check([case["case"] for case in fixture["cases"]] == list(expected), "trade: timer replay matrix")
    for case in fixture["cases"]:
        start, due, state = expected[case["case"]]
        check(case["fixture_start_tick"] == start and case["submission"] ==
              {"returned_timer_id": 1, "scheduled": state is not None, "due_tick": due},
              f"{case['case']}: timer ID and independent queue outcome")
        called = state == "called"
        events = [] if state is None else [{"timer_id": 1, "module": "c_washi", "declaration": declaration,
                                            "arguments": [901], "state": state, "wrapper_return": called}]
        check(case["polls"] == [{"tick": start, "dispatch": []}, {"tick": due - 1, "dispatch": []},
                                {"tick": due, "dispatch": events}, {"tick": due + 1, "dispatch": []}],
              f"{case['case']}: timer due and one-shot consumption")
        lookups = [] if state is None else [{"module": "c_washi", "declaration": declaration, "published_ids": []}]
        check(case["lookup_requests"] == lookups and case["received_arguments"] == ([901] if called else []),
              f"{case['case']}: late lookup, ID removal and callback value")
    return {"cases": len(expected), "calls": sum(case[2] == "called" for case in expected.values())}


def _compare_timer_state(report, role):
    fixture, source = report["scene_timer_state_fixture"], report["scene_timer_state_input"]
    check(fixture["scope"] == "synthetic_scene_timer_state", f"{role}: scene state scope")
    if role == "world":
        check(fixture["state"] == source["state"] == "scene_request_unavailable" and not fixture["cases"],
              "world: scene 71 is outside the selected route")
        return {"cases": 0, "writes": 0}
    frozen = json.loads(TIMER_REFERENCE.read_bytes())
    constants = frozen["callback"]["source_constants"]
    check(source["state"] == "resolved" and source["source_path"] == frozen["archive_source"]["member"]
          and source["definition_line"] == frozen["callback"]["line"]
          and source["write_line"] == 43 and source["lookup_key"] == "scene_auto_id",
          "trade: scene-state write source")
    check(source["constants"] == {
        "slot": {"name": "SubMoney_Flag", **constants["SubMoney_Flag"]},
        "value": {"name": "SubMoney_Enable", **constants["SubMoney_Enable"]},
    }, "trade: state index and value")
    check(fixture["state"] == "replayed" and fixture["fixture_scene_auto_id"] == 901, "trade: timer instance")
    expected = {
        "attached_original": ("written", 71, True, 0, 999, 999, None),
        "indexed_before_attachment": ("written", 71, False, 0, 999, 999, None),
        "indexed_without_object_manager": ("object_manager_missing", None, None, None, None, 0, None),
        "already_equal": ("unchanged", 71, True, 999, 999, 999, None),
        "removed": ("scene_missing", None, None, None, None, 0, None),
        "replacement_new_id": ("scene_missing", None, None, None, None, 0, 0),
        "same_auto_id": ("written", 80, False, 0, 999, 0, 999),
    }
    check([case["case"] for case in fixture["cases"]] == list(expected), "trade: state replay matrix")
    for case in fixture["cases"]:
        name = case["case"]
        event, = case["dispatch"]
        callback, = case["callback"]
        check(case["submission"]["due_tick"] == 601000 and case["submission"]["scheduled"]
              and not case["before_due"] and not case["after_due"]
              and event["state"] == "called" and event["arguments"] == [901] and callback["auto_id"] == 901,
              f"{name}: timer dispatch and lookup key")
        check((callback["state"], callback.get("table_id"), callback.get("attached"), callback.get("before"),
               callback.get("after"), case["original_word"], case["replacement_word"]) == expected[name],
              f"{name}: target and word values")
        if callback["state"] in ("written", "unchanged"):
            check(callback["slot"] == 1 and callback["setter_return"] is (callback["state"] == "written")
                  and callback["allocated_before"] is (name == "already_equal")
                  and callback["allocated_after"], f"{name}: setter and allocation result")
        else:
            check(callback["setter_return"] is None, f"{name}: no setter call")
    return {"cases": len(expected), "writes": sum(item[0] == "written" for item in expected.values())}


def _compare_player_entry(report, role):
    source, fixture = report["scene_player_entry_input"], report["scene_player_entry_fixture"]
    check(fixture["scope"] == "synthetic_scene_player_entry_guards", f"{role}: player entry fixture scope")
    if role == "world":
        check(source["state"] == fixture["state"] == "scene_request_unavailable" and not fixture["cases"],
              "world: scene 71 is skipped")
        return {"cases": 0, "guards_passed": 0}
    frozen = json.loads(ENTRY_REFERENCE.read_bytes())
    schedule = next(edge for edge in frozen["edges"] if edge.get("slot") == 26)
    flag_read = next(edge for edge in frozen["edges"] if edge["operation"] == "read")
    slot = next(slot for slot in frozen["slots"] if slot["slot"] == 26)
    check(source["state"] == "resolved" and fixture["state"] == "replayed", "trade: entry source")
    entry = source["entry"]
    check((entry["connection_key"], entry["slot"], entry["registration_column"], entry["state"]) ==
          (slot["module"], 26, slot["column"], "static_candidate")
          and all(entry["selected_registration"][field] == wanted for field, wanted in slot["first_registration"].items()),
          "trade: entry slot registration")
    check((source["entry_line"], source["timer_line"], source["delay_expression"], source["delay_steps"],
           source["target_declaration"], source["flag_read_line"]) ==
          (47, schedule["physical_line"], schedule["delay_expression_raw"], schedule["delay_logic_steps"],
           f"void {schedule['to']}(int,int)", flag_read["physical_line"]), "trade: delayed request and state read")
    config_row = source["definition"]
    check((config_row["table_id"], config_row["row_key"], config_row["path"], config_row["constant_line"]) ==
          (23, 481, "etc/define.txt", 20), "trade: actual table 23 row")
    expected = {
        "ready": (602001, "guards_passed", 999, 901),
        "before_flag_write": (2000, "flag_not_enabled", 0, 901),
        "same_due_tick": (601000, "guards_passed", 999, 901),
        "scene_removed": (602001, "scene_unavailable", None, None),
        "player_removed": (602001, "player_unavailable", None, None),
        "player_unloaded": (602001, "player_unavailable", None, None),
        "role_missing": (602001, "player_role_unavailable", None, None),
        "definition_missing": (602001, "definition_missing", None, None),
        "player_changed_scene": (602001, "guards_passed", 999, 902),
    }
    check([case["case"] for case in fixture["cases"]] == list(expected), "trade: player entry guard matrix")
    for case in fixture["cases"]:
        name = case["case"]
        due, outcome, flag, current = expected[name]
        check(case["entry_arguments"] == [901, 71, 7001] and case["submission"] ==
              {"returned_timer_id": 2, "scheduled": True, "due_tick": due}, f"{name}: entry vs timer request")
        before, dispatch, after = case["polls"]
        check([before["tick"], dispatch["tick"], after["tick"]] == [due - 1, due, due + 1]
              and not before["dispatch"] and not after["dispatch"], f"{name}: timer poll and consumption")
        read = dispatch["dispatch"][-1]
        check(read["timer_id"] == 2 and read["declaration"] == source["target_declaration"]
              and read["arguments"] == [901, 7001], f"{name}: delayed uses two integer arguments")
        if name == "same_due_tick":
            check([event["timer_id"] for event in dispatch["dispatch"]] == [1, 2], "same tick writer first")
        else:
            check(len(dispatch["dispatch"]) == 1, f"{name}: single fired timer")
        trace, = case["guards"]
        check((trace["state"], trace.get("flag_read"), trace.get("player_scene_auto_id")) == (outcome, flag, current),
              f"{name}: ordered early returns and read result")
    return {"cases": len(expected), "guards_passed": sum(case[1] == "guards_passed" for case in expected.values())}


def verify(archive, *, script_requests=False, dispatch_fixture=False, compiled_area_fixture=False, scene_timer=False,
           timer_state=False, player_entry=False):
    reference = json.loads(REFERENCE.read_bytes())
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    nav_by_id = {scene["scene_id"]: scene for scene in preload}
    timer_state = timer_state or player_entry
    scene_timer = scene_timer or timer_state
    script_requests = script_requests or dispatch_fixture or compiled_area_fixture or scene_timer
    script_reference = json.loads((SCRIPTS_REFERENCE / "reference.json").read_bytes()) if script_requests else None
    script_rows = []
    with tempfile.TemporaryDirectory(prefix="configured-startup-preload-") as temporary:
        root = Path(temporary)
        fixture, release = root / "preload.tar.gz", root / "world-resources.pyz"
        count, hashes, members = make_configured_archive(archive, fixture, preload, None, preload_marks=nav_by_id)
        package = build_release(release, root / "second.pyz")
        services = {}
        for service in ENTRIES:
            argv = [*ISOLATED_PYTHON, "-X", "utf8", str(release), str(fixture), "startup-preload", "--service", service]
            if script_requests:
                argv.append("--script-requests")
            if dispatch_fixture:
                argv.append("--script-dispatch-fixture")
            if compiled_area_fixture:
                argv.append("--compiled-area-callback-fixture")
            if scene_timer:
                argv.append("--scene-timer-fixture")
            if timer_state:
                argv.append("--scene-timer-state-fixture")
            if player_entry:
                argv.append("--scene-player-entry-fixture")
            run = subprocess.run(argv, capture_output=True, timeout=240)
            report = json.loads(run.stdout) if run.stdout else {}
            check(run.returncode == 0, f"{service}: {report.get('status')}: {run.stderr.decode(errors='replace')}")
            services[service] = compare(report, reference, nav_by_id, members, service, hashes)
            if script_requests:
                rows = _compare_scripts(report["script_requests"], service, script_reference)
                script_rows.extend(rows)
                if dispatch_fixture:
                    services[service]["dispatch_verified"] = _compare_dispatch(report, service, rows, script_reference)
                if compiled_area_fixture:
                    services[service]["compiled_area_verified"] = _compare_compiled_area(report, service)
                if scene_timer:
                    services[service]["scene_timer_verified"] = _compare_scene_timer(report, service)
                if timer_state:
                    services[service]["scene_timer_state_verified"] = _compare_timer_state(report, service)
                if player_entry:
                    services[service]["scene_player_entry_verified"] = _compare_player_entry(report, service)
    result = {"input_members": count, "release": package, "services": services}
    if script_requests:
        raw = (SCRIPTS_REFERENCE / "ordered-references.jsonl").read_bytes()
        observed = b"".join((json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
                            for row in script_rows)
        check(observed == raw and hashlib.sha256(observed).hexdigest() == script_reference["ordered_projection"]["sha256"],
              "ordered scene and area startup references")
        result["verified_script_references"] = len(script_rows)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--script-requests", action="store_true")
    parser.add_argument("--script-dispatch-fixture", action="store_true")
    parser.add_argument("--compiled-area-callback-fixture", action="store_true")
    parser.add_argument("--scene-timer-fixture", action="store_true")
    parser.add_argument("--scene-timer-state-fixture", action="store_true")
    parser.add_argument("--scene-player-entry-fixture", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, script_requests=args.script_requests,
                            dispatch_fixture=args.script_dispatch_fixture,
                            compiled_area_fixture=args.compiled_area_callback_fixture,
                            scene_timer=args.scene_timer_fixture, timer_state=args.scene_timer_state_fixture,
                            player_entry=args.scene_player_entry_fixture), indent=2))
