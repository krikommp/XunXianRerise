"""Verify configured startup, late scene loading and reuse against frozen archive inputs."""

import argparse
import csv
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE, compare as compare_preload
from verify_configured_scenes import ENTRIES, PRELOAD_REFERENCE, ROOT, SCENE_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


ON_DEMAND_REFERENCE = CATALOG.parent / "on-demand-scene-reference/reference.json"
ACCEPTANCE_REFERENCE = CATALOG.parent / "dual-line-acceptance-reference/reference.json"
AREA_REFERENCE = CATALOG.parent / "scene-area-reference/scene-areas.tsv"
STILL_DOOR_REFERENCE = CATALOG.parent / "duikang04-door-reference/still-initial-request/reference.json"
AREA_FIRST_REFRESH_REFERENCE = CATALOG.parent / "area-first-refresh-reference/reference.json"
CONSTRUCTION_WITNESSES = {
    "world": [
        (980, 33, 4), (2, 36, 26), (3, 41, 0), (4, 9, 0), (5, 2, 0), (6, 0, 0),
        (19, 5, 0), (20, 3, 0), (21, 22, 0), (22, 8, 0), (23, 22, 0), (95, 0, 0),
        (99, 0, 0), (3270, 0, 0), (3423, 1, 0),
    ],
    "trade": [(1127, 0, 0), (3260, 9, 6)],
}
SUCCESS_SCENES = {"world": 80, "trade": 580}
PRELOADED_SCENES = {"world": 177, "trade": 71}
SHARED_HOST_DIRECTORY = "fb_duikang04"
SHARED_HOST_SCENES = {"world": 442, "trade": 451}


def expected_areas(*scene_ids):
    with AREA_REFERENCE.open(encoding="utf-8-sig", newline="") as stream:
        return {int(row["scene_id"]): row for row in csv.DictReader(stream, delimiter="\t")
                if int(row["scene_id"]) in scene_ids}


def compare_shared_directory(result, original, attempts, next_instance_id):
    expected = expected_areas(80, 81)
    alias = result("load-scene-resources", scene_id=81)
    check(alias["state"] == "resources_loaded" and alias["resource_load"]["cache_state"] == "reused_directory"
          and alias["resource_load"]["cached_from_scene_id"] == 80 and alias["resource_load"]["attempts"] == []
          and alias["resource_load"]["navigation_requests"] == [attempt["path"] for attempt in attempts[:-1]]
          and alias["instance"]["instance_id"] == next_instance_id
          and alias["definition"]["scene_row"] == int(expected[81]["scene_line_1based"]),
          "world: scene 81 could not register from the detached scene 80 resources")
    first = result("scene-instance", scene_id=80)
    second = result("scene-instance", scene_id=81)
    check(first == original and second == result("scene-instance", instance_id=alias["instance"]["instance_id"]),
          "world: independent instance lookup")
    first_nav, second_nav = first["scene"]["navigation"], second["scene"]["navigation"]
    check(first_nav["sources"] == second_nav["sources"] and first_nav["entry"]["scene_id"] == 80
          and second_nav["entry"]["scene_id"] == 81, "world: shared navigation source with separate scene identity")
    check(result("mark-regions", scene_id=80)["sources"] == result("mark-regions", scene_id=81)["sources"]
          == [attempts[-1]["source"]], "world: shared mark source")
    effective = {}
    for scene_id, row in expected.items():
        areas = result("areas", scene_id=scene_id)
        effective[scene_id] = areas["effective_ids"]
        check(areas["scene_id"] == scene_id and areas["effective_ids"] == list(map(int, row["effective"].split("*"))),
              f"world: business areas for scene {scene_id}")
    return {"load": alias, "effective_areas": effective,
            "first_directory_read_attempts": len(attempts), "aliased_directory_read_attempts": 0}


def verify_hot_directory_host_filter(result, request, service, next_instance_id):
    admitted = SHARED_HOST_SCENES[service]
    blocked = 451 if service == "world" else 442
    expected = expected_areas(admitted, blocked)
    cold = result("load-scene-resources", scene_id=admitted)
    check(cold["state"] == "resources_loaded" and cold["resource_load"]["cache_state"] == "read_archive"
          and len(cold["resource_load"]["attempts"]) == 12 and cold["instance"]["instance_id"] == next_instance_id
          and cold["definition"]["directory"] == SHARED_HOST_DIRECTORY
          and cold["definition"]["scene_row"] == int(expected[admitted]["scene_line_1based"]),
          f"{service}: cross-line example must warm its directory")
    areas = result("areas", scene_id=admitted)["effective_ids"]
    check(areas == list(map(int, expected[admitted]["effective"].split("*"))), f"{service}: warmed scene areas")
    before = result("status")
    rejected = result("load-scene-resources", scene_id=blocked)
    check(rejected["definition"]["directory"] == SHARED_HOST_DIRECTORY
          and rejected["definition"]["scene_row"] == int(expected[blocked]["scene_line_1based"])
          and rejected["state"] == "skipped_host_type" and rejected["resource_load"] is None and rejected["instance"] is None,
          f"{service}: warm directory bypassed the host filter")
    check(result("status") == before and not request("scene-instance", scene_id=blocked)["ok"],
          f"{service}: filtered scene affected active instance state")
    return {"warmed": cold, "blocked": rejected, "warmed_area_ids": areas}


def verify_directory_door_state(result, request, first, second):
    mesh = "01010"
    door = {"mesh_id": mesh, "name": "taizi4_dzc_men"}
    initial = result("mesh-door-state", scene_id=451, **door)
    peer = result("mesh-door-state", scene_id=461, **door)
    check(initial["instance_id"] == first["instance_id"] and peer["instance_id"] == second["instance_id"]
          and initial["instance_id"] != peer["instance_id"]
          and initial["open"] and peer["open"] and initial["face_neighbors"] == peer["face_neighbors"]
          and initial["slots"] == [{"face": 2, "slot": 1, "target": 3}, {"face": 3, "slot": 0, "target": 2}],
          "trade: archived door adjacency before a local state change")
    archived = result("mesh-doors", scene_id=451, mesh_id=mesh)
    check(archived["source"]["sha256"] == "5b288f882d1455ddb34071fe0b44c2bd1b74ccdb5c4951108f1a41c6140797e9",
          "trade: door witness must use the archived mesh")
    check(not request("mesh-door-state", scene_id=451, mesh_id="02015", name="unused")["ok"],
          "trade: unlisted mesh must stay unavailable")
    expected_closed = [list(row) for row in initial["face_neighbors"]]
    expected_closed[0][1] = expected_closed[1][0] = 0xffffffff
    initialization = result("still-door-init", scene_id=451, area_id=3260, key=6, candidate_draws=[0])
    projected = initialization["request"]
    check(initialization["instance_id"] == first["instance_id"] and projected["refresh_line"] == 7
          and projected["marker_alias"] == "_dzc_men4" and projected["still"]["key"] == 9037
          and projected["still"]["line"] == 895 and projected["door_leaf"]["key"] == 74
          and projected["door_leaf"]["line"] == 75 and projected["name"] == door["name"]
          and projected["initial_state"] == 0 and projected["state_source"] is None and projected["closed"],
          "trade: archived static-object door request")
    closed = initialization["door"]
    check(not closed["open"] and closed["face_neighbors"] == expected_closed
          and result("mesh-door-state", scene_id=461, **door) == peer,
          "trade: closing a door changed the wrong slots or affected the peer instance")
    current = result("mesh-adjacency", scene_id=451, mesh_id=mesh, face_index=2)
    other = result("mesh-adjacency", scene_id=461, mesh_id=mesh, face_index=2)
    check(current["neighbor_slots"][1]["target_face"] is None and other["neighbor_slots"][1]["target_face"] == 3
          and result("mesh-doors", scene_id=451, mesh_id=mesh) == archived, "trade: current adjacency and archive bytes diverged incorrectly")
    reopened = result("mesh-door-set", scene_id=451, closed=False, **door)
    check(reopened == initial and result("mesh-door-state", scene_id=461, **door) == peer,
          "trade: reopening must restore only the targeted instance")
    registration = verify_object_registration(result, "still", 451, 3260, 6, 9037, 10324)
    check(registration["object"]["door_initialization"]["applied"]
          and registration["object"]["state"] == 0
          and registration["object"]["navigation_source"] == "archive_mesh"
          and registration["object"]["navigation_id"] == "0x2210000200000003"
          and registration["events"][2:4] == ["still_state_written", "door_state_applied"]
          and result("mesh-door-state", scene_id=461, **door) == peer
          and not result("mesh-door-state", scene_id=451, **door)["open"],
          "trade: object initialization must apply its door before joining the region")
    return {"initial": initial, "initialization": initialization, "closed": closed, "reopened": reopened,
            "unaffected_instance": peer, "first_refresh_registration": registration}


def verify_object_registration(result, kind, scene_id, area_id, key, template_id, appearance_id):
    query = {"scene_id": scene_id, "area_id": area_id}
    fields = {**query, "kind": kind, "key": key, "candidate_draws": [0]}
    before = result("scene-refresh-objects", **query)
    rejected = result("scene-first-refresh", **fields, reject_space=True)
    check(rejected["state"] == "space_rejected" and result("scene-refresh-objects", **query) == before,
          "first refresh: rejected object left a live index")
    initialized = result("scene-first-refresh", **fields)
    obj = initialized["object"]
    after = result("scene-refresh-objects", **query)
    check(initialized["state"] == "initialized" and obj["template_id"] == template_id
          and obj["appearance_id"] == appearance_id and obj["area_id"] == area_id
          and obj["refresh"]["key"] == key and after["scene_objects"] == [obj] and after["area_objects"] == [obj]
          and after["spatial_objects"][0]["object_id"] == obj["object_id"]
          and result("scene-first-refresh", **fields)["state"] == "already_initialized"
          and result("scene-refresh-objects", **query) == after,
          "first refresh: scene, space, area or once-only registration differs")
    return {**initialized, "rejected_space": rejected, "indexes": after}


def verify_positive_distance_still_witness(result):
    cases = [
        (3, [0] * 50, [2366.7900390625, 1469.93994140625], "0xa2c00000000c9255", "same_rectangle", None),
        (4, [0] * 50, [2399.139892578125, 1410.1300048828125], "0xa2800000000324ef", "same_rectangle", None),
        (4, [90] + [0] * 49, [2400.139892578125, 1411.1300048828125], "0xa2800000000324fa",
         "crossed_rectangle", "0xa2800000000324ef"),
    ]
    witnesses = []
    for key, direction_draws, expected_xz, expected_id, expected_branch, expected_start in cases:
        dispatch = result("refresh-first-dispatch", scene_id=80, area_id=980, kind="still", key=key,
                          candidate_draws=[0] * 50, direction_draws=direction_draws)
        nav = dispatch["records"][0]["attempts"][0]["marker_navigation"]
        pos = nav["positive_distance"]
        check(nav["status"] == "rectangle_bound" and nav["portal_xz"] == expected_xz
              and nav["navigation_id"] == expected_id and pos["branch"] == expected_branch
              and pos["resolved_distance"] == 1.0
              and (expected_start is None or pos["start_navigation_id"] == expected_start),
              f"world: positive-distance still witness mismatch for key {key} ({expected_branch})")
        witnesses.append({"key": key, "angle": direction_draws[0], "navigation": nav})
    return witnesses


def verify_triangle_npc_witness(result):
    query = {"scene_id": 451, "area_id": 3260}
    fields = {**query, "kind": "npc", "key": 9, "candidate_draws": [0]}
    before = result("scene-refresh-objects", **query)
    rejected = result("scene-first-refresh", **fields, reject_space=True)
    check(rejected["state"] == "space_rejected" and result("scene-refresh-objects", **query) == before,
          "trade: rejected triangle NPC left a live index")
    initialized = result("scene-first-refresh", **fields)
    obj = initialized["object"]
    after = result("scene-refresh-objects", **query)
    check(initialized["state"] == "initialized" and obj["template_id"] == 34420 and obj["appearance_id"] == 10274
          and obj["navigation_id"] == "0x2210000000000000" and obj["navigation_source"] == "archive_mesh"
          and obj["ground_height"] == 46.0
          and obj["position_xz"] == [583.4650268554688, 381.1919860839844]
          and after["scene_objects"] == [*before["scene_objects"], obj]
          and after["area_objects"] == [*before["area_objects"], obj]
          and any(item["object_id"] == obj["object_id"] and item["cell"] == [583, 381]
                  for item in after["spatial_objects"])
          and result("scene-first-refresh", **fields)["state"] == "already_initialized"
          and result("scene-refresh-objects", **query) == after,
          "trade: triangle NPC key 9 registration or coordinates differ")
    expected_ids = {
        5: "0x2110000700000022", 6: "0x2110000700000012", 7: "0x2110000700000021",
        8: "0x2110000700000053", 9: "0x2210000000000000",
    }
    bindings = {}
    for key, expected_id in expected_ids.items():
        dispatch = result("refresh-first-dispatch", scene_id=451, area_id=3260, kind="npc", key=key,
                          candidate_draws=[0])
        nav = dispatch["records"][0]["attempts"][0]["marker_navigation"]
        check(nav["status"] == "mesh_bound" and nav["navigation_id"] == expected_id,
              f"trade: triangle NPC key {key} navigation ID mismatch")
        bindings[key] = nav
    return {**initialized, "rejected_space": rejected, "triangle_bindings": bindings}


def verify_area_first_refresh(result, witness):
    keys = {"scene_id": witness["scene_table_123"]["key"], "area_id": witness["area_table_121"]["key"]}
    before = result("scene-refresh-objects", **keys)
    report = result("area-first-refresh", **keys, seed=0)
    expected_routes = witness["routes_in_dispatch_order"]
    check(report["draw_source"] == "offline_seeded" and len(report["routes"]) == len(expected_routes),
          "area first refresh: wrong randomness source or route count")
    new_ids = []
    for route, expected in zip(report["routes"], expected_routes, strict=True):
        check(route["kind"] == expected["kind"] and "mb/" + route["path"] == expected["request_path"]
              and route["status"] == expected["status"]
              and route["source"]["sha256"] == expected["sha256"]
              and len(route["rows"]) == len(expected["rows"]), "area first refresh: source or route differs")
        for row, expected_row in zip(route["rows"], expected["rows"], strict=True):
            check(row["physical_lines"] == expected_row["physical_lines_1based"]
                  and row["refresh_key"] == expected_row["refresh_key"]
                  and row["configured_count_raw"] == expected_row["cells_0based"]["6"]
                  and row["time_or_weather_columns"] == expected_row["has_value_columns_11_to_13"],
                  "area first refresh: original row order or fields differ")
            if row["status"] == "dispatch_inputs":
                check(len(row["attempts"]) == expected_row["configured_quantity"], "area first refresh: lost attempts")
            if expected_row["configured_quantity"] == 0:
                check(row["status"] == "nonpositive_count" and not row["attempts"],
                      "area first refresh: explicit zero produced attempts")
            new_ids.extend(attempt["object_id"] for attempt in row["attempts"] if attempt["state"] == "initialized")
    after = result("scene-refresh-objects", **keys)
    stable = result("area-first-refresh", **keys, seed=0)
    check(new_ids and [item["object_id"] for item in after["area_objects"]] ==
          [item["object_id"] for item in before["area_objects"]] + new_ids
          and not any(attempt["state"] == "initialized" for route in stable["routes"]
                      for row in route["rows"] for attempt in row["attempts"])
          and result("scene-refresh-objects", **keys) == after, "area first refresh: index or retry mismatch")
    return {**report, "registered_count": len(new_ids)}


def verify_referenced_door_lock(result, witness):
    scene = witness["scene_table_123"]["key"]
    area = witness["area_table_121"]["key"]
    refresh = witness["still_refresh"]
    lock = witness["door_lock_table_504"]
    marker = witness["mark"]
    mesh = witness["point_named_dnm"]["mesh"]
    entry = result("load-scene-resources", scene_id=scene)
    check(entry["state"] == "resources_loaded", "world: lock witness scene resources could not be loaded")
    initialization = result("still-door-init", scene_id=scene, area_id=area, key=refresh["key"], candidate_draws=[0])
    request, door = initialization["request"], initialization["door"]
    check(initialization["instance_id"] == entry["instance"]["instance_id"]
          and request["refresh_line"] == refresh["physical_line_1based"]
          and request["marker_alias"] == marker["alias"]
          and request["marker_position"] == [float(value) for value in marker["position_raw"].strip("{}").split(",")]
          and request["still"]["key"] == witness["still_table_87"]["key"]
          and request["door_leaf"]["key"] == witness["door_leaf_table_503"]["key"]
          and request["default_state_key"] == lock["key"]
          and request["state_source"] == {"table_id": 504, "key": lock["key"], "path": "object/door_lock.txt",
                                          "line": lock["physical_line_1based"]}
          and request["initial_state"] == int(lock["cells_0based"]["3"])
          and request["name"] == mesh["key"] and request["closed"]
          and not door["open"] and [slot["face"] for slot in door["slots"]] == mesh["face_indices"],
          "world: initial door request differs from the frozen nonzero lock reference")
    return initialization


def verify_scene_construction(release, archive, service):
    scene_id = 80 if service == "world" else 451
    area_id = 980 if service == "world" else 3260
    blocked = 96 if service == "world" else 442
    request = {"op": "load-scene-resources", "scene_id": scene_id, "initialize": True}
    requests = [{**request, "scene_id": blocked}, request, request,
                {"op": "scene-refresh-objects", "scene_id": scene_id, "area_id": area_id}, {"op": "shutdown"}]
    args = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
            "--from-config", "--service", service, "--configured-preload", "--on-demand-resources",
            "--offline-first-refresh"]
    run = subprocess.run(args, cwd=archive.parent, text=True, encoding="utf-8", capture_output=True, timeout=240,
                         input="".join(json.dumps(item) + "\n" for item in requests))
    check(run.returncode == 0, f"{service}: scene construction process failed: {run.stderr}")
    startup, *replies = map(json.loads, run.stdout.splitlines())
    check(len(replies) == len(requests) and all(item["ok"] for item in replies),
          f"{service}: construction request failed: {[item for item in replies if not item['ok']]}")
    rejected, loaded, repeat, objects, _ = (item["result"] for item in replies)
    check(rejected["state"] == ("resource_load_failed" if service == "world" else "skipped_host_type")
          and rejected["instance"] is None and "construction" not in rejected,
          f"{service}: blocked scene reached construction")
    receipt = loaded["construction"]
    instance = loaded["instance"]["instance_id"]
    check(receipt["instance_id"] == instance == len(startup["resource_instances"]) + 1
          and receipt["script_projection_state"] == "collected"
          and repeat["construction"] == "initialized" and repeat["instance"] == loaded["instance"],
          f"{service}: construction publication or repeat read differed")
    area_ids = [key for key, _, _ in CONSTRUCTION_WITNESSES[service]]
    check(receipt["area_index_ids"] == receipt["area_list_ids"] == area_ids,
          f"{service}: effective area order differed")
    for area in receipt["areas"]:
        check(area["events"] == ["area_index_registered", "first_refresh_returned",
                                 "area_script_request_projected", "area_list_appended"]
              and [route["kind"] for route in area["first_refresh"]["routes"]] == ["npc", "still"]
              and [arg["value"] for arg in area["script_request"]["arguments"]] == [instance, area["area_id"]],
              f"{service}: area {area['area_id']} construction order or script arguments differed")
    observed = [(area["area_id"], *(len(route["rows"]) for route in area["first_refresh"]["routes"]))
                for area in receipt["areas"]]
    check(observed == CONSTRUCTION_WITNESSES[service], f"{service}: ordered refresh rows differed: {observed}")
    scene_request = receipt["scene_script_request"]
    if service == "trade":
        check(scene_request["connection_key"] == "c_pk"
              and [arg["value"] for arg in scene_request["arguments"]] == [instance, scene_id]
              and [area["script_request"]["connection_key"] for area in receipt["areas"]] ==
              ["a_diaocha2", "a_fb_duikang04"], "trade: scene or area script request differed")
    else:
        check(scene_request["state"] == "no_module" and receipt["areas"][11]["script_request"]["connection_key"] == "a_trans",
              "world: scene script or registered transition area differed")
    check(objects["area_objects"] and len(objects["scene_objects"]) == len(objects["spatial_objects"]),
          f"{service}: scene returned without the constructed objects")
    expected_count = 947 if service == "world" else 15
    check(len(objects["scene_objects"]) == expected_count,
          f"{service}: expected {expected_count} constructed objects, got {len(objects['scene_objects'])}")
    if service == "trade":
        npc_rows = receipt["areas"][1]["first_refresh"]["routes"][0]["rows"]
        check(all(attempt["state"] == "initialized" for row in npc_rows for attempt in row["attempts"]),
              "trade: triangle NPC rows did not all initialize during scene construction")
    return {"construction": receipt, "object_count": len(objects["scene_objects"])}


def verify_main_table(command, root, service, expected):
    args = [*command, "boot", "--from-config", "--service", service, "--main-id", str(expected["table_id"])]
    process = subprocess.run(args, cwd=root, capture_output=True, check=True, timeout=240)
    report = json.loads(process.stdout)
    locale = report[expected["boot_output_key"]]
    check(report["configuration"]["entry"] == ENTRIES[service]
          and locale["status"] == "loaded"
          and all(locale[field] == expected[field] for field in ("table_id", "key", "column", "value"))
          and locale["line"] == expected["physical_line_1based"] and locale["raw"] == expected["raw_cell"]
          and all(locale["source"][field] == expected["source"][field]
                  for field in ("source", "path", "root_block", "size_bytes", "sha256")),
          f"{service}: configured startup table value or source differs")
    return locale


def verify_resident(release, archive, service, selected, reference, lock_witness, area_witness):
    scene_id = SUCCESS_SCENES[service]
    preloaded_id = PRELOADED_SCENES[service]
    other_scene_id = next(key for key in SUCCESS_SCENES.values() if key != scene_id)
    detached = archive.with_suffix(".detached")
    args = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
            "--from-config", "--service", service, "--configured-preload", "--on-demand-resources",
            "--refresh-templates", "--offline-first-refresh"]
    with subprocess.Popen(args, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        def receive():
            data = lines.get(timeout=240)
            check(data is not None, f"{service}: resource session terminated early")
            return json.loads(data)

        def request(op, **fields):
            process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
            process.stdin.flush()
            return receive()

        def result(op, **fields):
            reply = request(op, **fields)
            check(reply["ok"], f"{service}: {op}: {reply}")
            return reply["result"]

        Thread(target=collect, daemon=True).start()
        try:
            startup = receive()
            check(startup["configuration"] == ENTRIES[service] and startup["world_root"] == ROOT
                  and startup["state"] == "ready"
                  and [item["scene_id"] for item in startup["resource_instances"]] == selected
                  and startup["on_demand_resources"] == [], f"{service}: startup resource set")
            preloaded_scene = result("scene-instance", scene_id=preloaded_id)
            for absent_id in (scene_id, 96):
                check(not request("scene-instance", scene_id=absent_id)["ok"],
                      f"{service}: non-preloaded resource instance {absent_id} present at startup")
            check(not request("load-scene-resources", scene_id=2**31 - 1)["ok"],
                  f"{service}: unknown table key accepted")

            failed = result("load-scene-resources", scene_id=96)
            missing_scene = reference["96"]
            expected_state = "resource_load_failed" if service == "world" else "skipped_host_type"
            check(failed["definition"]["scene_row"] == missing_scene["physical_line_1based"]
                  and failed["state"] == expected_state and failed["instance"] is None,
                  f"{service}: incomplete resource set registered")
            if service == "world":
                check(failed["resource_load"]["attempts"] == missing_scene["offline_attempts"],
                      f"{service}: failure did not terminate before later resources")
            else:
                check(failed["resource_load"] is None, f"{service}: excluded scene reached resource loader")
            check(not request("scene-instance", scene_id=96)["ok"], f"{service}: missing scene became resident")

            skipped = result("load-scene-resources", scene_id=other_scene_id)
            check(skipped["state"] == "skipped_host_type" and skipped["instance"] is None
                  and skipped["resource_load"] is None, f"{service}: cross-line request was not rejected early")

            loaded = result("load-scene-resources", scene_id=scene_id)
            check(loaded["resource_load"]["cache_state"] == "read_archive", f"{service}: expected cold resource read")
            expected = reference[str(scene_id)]
            cells = expected["raw_cells_0based"]
            check((loaded["state"], loaded["definition"]["scene_row"], loaded["definition"]["directory"],
                   loaded["definition"]["scene_type"]) ==
                  ("resources_loaded", expected["physical_line_1based"], cells["0"], int(cells["3"])),
                  f"{service}: loaded scene table definition")
            expected_paths = expected["mode0_and_mark_request_order_if_no_failure"]
            attempts = loaded["resource_load"]["attempts"]
            check([attempt["path"] for attempt in attempts] == expected_paths,
                  f"{service}: late resource order")
            for attempt in attempts:
                source = expected["raw_archive_inventory"][attempt["path"]]
                check(all(attempt["source"][key] == source[key] for key in ("sha256", "size_bytes", "origin", "source")),
                      f"{service}: late resource bytes for {attempt['path']}")

            entry = loaded["instance"]
            check(entry["instance_id"] == len(selected) + 1, f"{service}: failed request consumed an instance ID")
            original = result("scene-instance", instance_id=entry["instance_id"])
            cross_host = verify_hot_directory_host_filter(result, request, service, entry["instance_id"] + 1)
            warm_entry = cross_host["warmed"]["instance"]
            archive.rename(detached)
            check(not archive.exists(), f"{service}: archive could not be detached")
            alias = None
            entries = [entry, warm_entry]
            blocked = cross_host["blocked"]
            check(result("load-scene-resources", scene_id=blocked["scene_id"]) == blocked,
                  f"{service}: a cached directory bypassed host filtering after detach")
            if service == "world":
                alias = compare_shared_directory(result, original, attempts, warm_entry["instance_id"] + 1)
                entries.append(alias["load"]["instance"])
            else:
                same_host = result("load-scene-resources", scene_id=461)
                check(same_host["state"] == "resources_loaded"
                      and same_host["resource_load"]["cache_state"] == "reused_directory"
                      and same_host["resource_load"]["cached_from_scene_id"] == 451
                      and same_host["resource_load"]["attempts"] == []
                      and same_host["instance"]["instance_id"] == warm_entry["instance_id"] + 1
                      and result("areas", scene_id=461)["effective_ids"] ==
                      list(map(int, expected_areas(461)[461]["effective"].split("*"))),
                      "trade: same-directory positive control after cross-line rejection")
                entries.append(same_host["instance"])
                cross_host["same_host_reuse"] = same_host
                cross_host["isolated_door_state"] = verify_directory_door_state(result, request, warm_entry, same_host["instance"])
            preloaded = result("load-scene-resources", scene_id=preloaded_id)
            reuse = result("load-scene-resources", scene_id=scene_id)
            check(preloaded["state"] == reuse["state"] == "already_resident"
                  and reuse["instance"] == entry and reuse["resource_load"] is None,
                  f"{service}: cached scene did not survive detachment")
            check(result("scene-instance", scene_id=preloaded_id) == preloaded_scene
                  and result("scene-instance", instance_id=preloaded_scene["instance_id"]) == preloaded_scene,
                  f"{service}: detached default scene queries changed")
            check(result("scene-instance", scene_id=scene_id) == original
                  and result("scene", scene_id=scene_id)["navigation"]["requests"] == expected_paths[:-1],
                  f"{service}: detached scene queries changed")
            status = result("status")
            check(status["on_demand_resources"] == entries and
                  status["resource_instances"] == [*startup["resource_instances"], *entries],
                  f"{service}: resource instance accounting")
            if service == "world":
                check(not request("load-scene-resources", scene_id=96)["ok"],
                      f"{service}: cache accepted an incomplete resource set")
            check(result("load-scene-resources", scene_id=other_scene_id) == skipped,
                  f"{service}: host rejection depended on resource archive")
            if service == "world":
                npc = verify_object_registration(result, "npc", 80, 980, 1, 6110, 3585)
                obj = npc["object"]
                check(obj["navigation_id"] == "0xa300000000327858" and obj["refresh"]["line"] == 2
                      and npc["indexes"]["spatial_objects"][0]["cell"] == [2456, 1339]
                      and abs(obj["ground_height"] - 3.986194) < 1e-5,
                      "world: initial NPC position and source differ from the frozen first-refresh witness")
                positive_stills = verify_positive_distance_still_witness(result)
                detached.rename(archive)
                lock_validation = {"referenced_door_lock": verify_referenced_door_lock(result, lock_witness),
                                   "first_refresh_npc": npc,
                                   "positive_distance_stills": positive_stills}
            else:
                lock_validation = {"triangle_npc_witness": verify_triangle_npc_witness(result)}
                missing = result("area-first-refresh", scene_id=71, area_id=2128)
                check([route["status"] for route in missing["routes"]] == ["missing_file", "missing_file"]
                      and all(route["source"] is None and not route["rows"] for route in missing["routes"]),
                      "trade: missing files must leave two empty first-refresh routes")
            area_validation = verify_area_first_refresh(result, area_witness)
            expected_area_count = 336 if service == "world" else 13
            check(area_validation["registered_count"] == expected_area_count,
                  f"{service}: expected {expected_area_count} area-first-refresh objects, got {area_validation['registered_count']}")
            result("shutdown")
            check(process.wait(timeout=20) == 0, f"{service}: session shutdown")
            return {"startup_instances": len(selected), "checked_preloaded_scene": preloaded_id,
                    "queries_unchanged_after_detach": True, "scene96": failed, "loaded": loaded,
                    "wrong_line": skipped, "cache_hit": reuse, "shared_directory": alias,
                    "hot_directory_host_filter": cross_host, "area_first_refresh": area_validation, **lock_validation}
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if detached.exists():
                detached.rename(archive)


def verify(source, services):
    reference = json.loads(ON_DEMAND_REFERENCE.read_bytes())["scenes"]
    explicit_scenes = json.loads(SCENE_REFERENCE.read_bytes())
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    routing = json.loads(ROUTES_REFERENCE.read_bytes())
    acceptance = json.loads(ACCEPTANCE_REFERENCE.read_bytes())
    lock_witness = json.loads(STILL_DOOR_REFERENCE.read_bytes())["nonzero_lock_example"]
    area_witnesses = {row["service"]: row for row in json.loads(AREA_FIRST_REFRESH_REFERENCE.read_bytes())["selected"]}
    navigation = {row["scene_id"]: row for row in preload}
    with TemporaryDirectory(prefix="configured-on-demand-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        extra_folders = [reference["580"]["raw_cells_0based"]["0"], SHARED_HOST_DIRECTORY]
        if "world" in services:
            extra_folders.append(lock_witness["scene_table_123"]["cells_0based"]["0"])
        count, config_hashes, members = make_configured_archive(
            source, archive, preload, explicit_scenes, preload_marks=list(navigation),
            extra_scene_folders=extra_folders)
        package = build_release(release, root / "repeat.pyz")
        results = {}
        for service in services:
            print(f"Verifying {service} startup and resident queries", file=sys.stderr, flush=True)
            command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name]
            main_table = verify_main_table(command, root, service, acceptance["shared_main_table"])
            process = subprocess.run([*command, "startup-preload", "--service", service], cwd=root,
                                     capture_output=True, check=True, timeout=240)
            startup = json.loads(process.stdout)
            check(startup["configuration"]["world_root_in_payload"] == ROOT, f"{service}: configuration root")
            verified = compare_preload(startup, routing, navigation, members, service, config_hashes)
            selected = verified["selected_ids"]
            frozen = acceptance["services"][service]
            config = frozen["configuration"]
            check(all(config_hashes[item["path_in_payload"]] == item["sha256"] for item in config["config_chain"])
                  and selected == frozen["cases"]["default_preload"]["scene_ids_in_order"],
                  f"{service}: consolidated configuration or default scene order differs")
            result = verify_resident(release, archive, service, selected, reference, lock_witness, area_witnesses[service])
            result["full_scene_construction"] = verify_scene_construction(release, archive, service)
            result["startup"] = {
                "configuration": startup["configuration"]["entry"],
                "world_root": startup["configuration"]["world_root_in_payload"],
                "table_123": startup["scene_table_members"][0],
                "main_table_value": main_table,
                "selected_scene_ids": selected,
                "skipped_scene_ids": verified["skipped_ids"],
                "mesh_requests": verified["dnm_requests"],
            }
            results[service] = result
    return {"scope": "offline_configured_resource_acceptance", "passed": True, "input_members": count,
            "release": package, "cases": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--service", choices=ENTRIES)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, (args.service,) if args.service else ENTRIES), indent=2))
