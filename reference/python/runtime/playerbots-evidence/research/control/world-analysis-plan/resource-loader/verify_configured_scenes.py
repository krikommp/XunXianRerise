"""Build the offline loader and compare both configured scene paths with frozen data."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_resource_app import CATALOG, ISOLATED_PYTHON, WORLD, build_release, check, data_group


ROOT = "runtime/xx/shm/TTYGZS"
PAYLOAD = WORLD.removesuffix(ROOT + "/")
ENTRIES = {"world": f"{ROOT}/debugS/gzs_cfg1.txt", "trade": f"{ROOT}/debugS/gzs_cfg9.txt"}
INCLUDES = ("runtime/xx/shm/cmncfg.txt", f"{ROOT}/debugS/gzs_cfg_cmn.txt", "runtime/xx/shm/gsdbcfg.txt")
FIXED = ("area/height.float", "area/recttree.drt", "area/sitelist.txt", "area/relation.dar")
PRELOAD_REFERENCE = CATALOG.parent / "mode0-navigation-reference/startup-reference.json"
SCENE_REFERENCE = CATALOG.parent / "scene-process-reference/reference.json"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def put(checks, name, expected, actual):
    checks[name] = {"expected": expected, "actual": actual, "pass": actual == expected}


def make_configured_archive(original, destination, preload, scenes, *, preload_marks=(), extra_scene_folders=()):
    required = set()
    for row in preload:
        directory = row["scene_folder"]
        required.update(f"resource/scn/{directory}/{path}" for path in FIXED)
        required.update(f"resource/scn/{directory}/area/{name}" for name in row["dnm_request_order"])
        if row["scene_id"] in preload_marks:
            required.add(f"resource/scn/{directory}/mark.xml")
    explicit = tuple(f"resource/scn/{scenes[f'scene{scene_id}']['directory']}/" for scene_id in (80, 96)) if scenes else ()
    explicit += tuple(f"resource/scn/{folder}/" for folder in extra_scene_folders)
    configs = {PAYLOAD + path: path for path in (*ENTRIES.values(), *INCLUDES)}
    expected = {}
    with CATALOG.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter="\t")
        next(rows)
        for path, size, digest, *_ in rows:
            group = data_group(path)
            if (group and group != "scn") or path in required or path.startswith(explicit) or WORLD + path in configs:
                expected[WORLD + path] = (int(size), digest)
    check({WORLD + path for path in required} <= expected.keys(), "frozen preload members are incomplete")
    absent = WORLD + scenes["scene96"]["absent_archive_member_world_relative"] if scenes else None
    seen, config_hashes = set(), {}
    with tarfile.open(original, "r|gz") as source, tarfile.open(destination, "w:gz", compresslevel=1) as output:
        for member in source:
            path = member.name
            check(path != absent, f"previously absent input now exists: {path}")
            if path not in expected and path not in configs:
                continue
            check(path not in seen and member.isfile(), f"unexpected payload member: {path}")
            with source.extractfile(member) as stream:
                raw = stream.read()
            digest = sha(raw)
            if path in expected:
                check(expected[path] == (len(raw), digest), f"catalog mismatch: {path}")
            if path in configs:
                config_hashes[configs[path]] = digest
            copied = tarfile.TarInfo(path)
            copied.size = len(raw)
            copied.mtime = member.mtime
            output.addfile(copied, io.BytesIO(raw))
            seen.add(path)
    check(seen == expected.keys() | configs.keys(), "configured input subset is incomplete")
    return len(seen), config_hashes, expected


def preload_checks(checks, command, preload, members, service, config_hashes):
    boot = subprocess.run([*command, "boot", "--from-config", "--service", service, "--preload-scenes",
                           "--navigation", "--main-id", "123", "--dynamic-id", "22", "--component", "height",
                           "--interlocution-year", "2026"], capture_output=True, timeout=240)
    if boot.returncode:
        detail = boot.stderr.decode(errors="replace")[-2000:]
        if boot.stdout:
            result = json.loads(boot.stdout)
            detail += repr({key: value for key, value in result.items() if "error" in key or "unresolved" in key})
            detail += repr({key: scene["navigation"] for key, scene in result.get("scenes", {}).items()
                            if scene.get("navigation", {}).get("status") == "failed"})
            detail += repr({key: value["errors"] for key, value in result.items()
                            if isinstance(value, dict) and value.get("errors")})
        raise RuntimeError(f"{service} boot exit {boot.returncode}: {detail}")
    result = json.loads(boot.stdout)
    configuration = result["configuration"]
    put(checks, "configuration_entry", ENTRIES[service], configuration["entry"])
    put(checks, "active_configuration_order", [ENTRIES[service], *INCLUDES], configuration["files"])
    put(checks, "configuration_root", {"root": ROOT, "source": "executable_directory_parent"},
        {"root": configuration["world_root_in_payload"], "source": configuration["root_source"]})
    put(checks, "preload_scene_order", [row["scene_id"] for row in preload], list(map(int, result["scenes"])))
    for row in preload:
        scene_id = row["scene_id"]
        scene = result["scenes"][str(scene_id)]
        ordered = [*FIXED[:3], *(f"area/{name}" for name in row["dnm_request_order"]), FIXED[-1]]
        expected = {
            "type": row["scene_type"], "directory": row["scene_folder"], "status": "loaded",
            "requests": ordered, "sha256": {
                path: members[f"{WORLD}resource/scn/{row['scene_folder']}/{path}"][1] for path in ordered},
        }
        nav = scene["navigation"]
        put(checks, f"preload_{scene_id}", expected,
            {"type": scene["type"], "directory": scene["directory"], "status": nav["status"],
             "requests": nav.get("requests"), "sha256": {
                 path: source["sha256"] for path, source in nav.get("sources", {}).items()}})
    return {path: config_hashes[path] for path in configuration["files"]}


def resident_queries(command, archive, service, *, refresh_templates=False, extra_npc_key=None,
                     marker_groups=(), dispatch_samples=(), placement_samples=()):
    argv = [*command, "serve-scenes", "--from-config", "--service", service,
            "--scene-id", "96", "--scene-id", "80", "--trace-navigation"]
    if refresh_templates:
        argv.append("--refresh-templates")
    detached = archive.with_name("detached.tar.gz")
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        Thread(target=collect, daemon=True).start()

        def receive(timeout=10):
            line = lines.get(timeout=timeout)
            check(line is not None, f"{service} resident process closed before replying")
            return json.loads(line)

        def request(operation, **fields):
            process.stdin.write(json.dumps({"op": operation, **fields}) + "\n")
            process.stdin.flush()
            response = receive()
            check(response["ok"], f"{service}: {operation}: {response}")
            return response["result"]

        def query():
            result = {f"scene{scene_id}": request("scene", scene_id=scene_id) for scene_id in (80, 96)}
            result["areas"] = request("areas", scene_id=80)
            result["marker"] = request("marker", scene_id=80, alias="xsc_niaowo", index=0)
            result["height"] = request("height", scene_id=80, x=2344.04, z=1394.77)
            for kind in ("npc", "still"):
                result[kind] = request("refresh", scene_id=80, area_id=980, kind=kind, key=1)
            if extra_npc_key is not None:
                result["npc_multi"] = request("refresh", scene_id=80, area_id=980, kind="npc", key=extra_npc_key)
            if marker_groups:
                result["marker_groups"] = {
                    alias: [request("marker", scene_id=80, alias=alias, index=index) for index in range(-1, count + 1)]
                    for alias, count in marker_groups
                }
            if dispatch_samples:
                result["first_dispatch"] = {
                    label: request("refresh-first-dispatch", scene_id=80, area_id=980, kind=kind, key=key,
                                   candidate_draws=draws)
                    for label, kind, key, draws in dispatch_samples
                }
            if placement_samples:
                result["npc_free_point"] = {
                    label: request("npc-free-point", scene_id=80, area_id=980, kind="npc", key=1,
                                   attempt_index=0, candidate_draws=[17], occupancy=occupancy,
                                   dummy_result=dummy_result)
                    for label, occupancy, dummy_result in placement_samples
                }
            return result

        try:
            status = receive(timeout=180)
            before = query()
            archive.rename(detached)
            check(not archive.exists() and process.poll() is None, "resident query input was not detached")
            after = query()
            check(request("shutdown") == {"state": "stopped"} and process.wait(timeout=10) == 0,
                  f"{service} did not shut down cleanly")
            return status, before, after
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if detached.exists():
                detached.rename(archive)


def explicit_checks(checks, status, result, scenes, service):
    good, bad = scenes["scene80"], scenes["scene96"]
    put(checks, "resident_configuration", [ENTRIES[service], ROOT],
        [status["configuration"], status["world_root"]])
    put(checks, "scene_states", ["degraded", 1, "ready", "failed"],
        [status["state"], status["ready_scenes"], status["scenes"]["80"]["state"], status["scenes"]["96"]["state"]])
    put(checks, "scene80_areas", good["effective_area_ids"], result["areas"]["effective_ids"])
    catalog = scenes["catalog_sources"]
    source_files = result["npc"]["source_files"]
    table_sources = {"index": source_files["index"], "121": source_files["area_table"][0],
                     "123": source_files["scene_table"][0]}
    for key, source in table_sources.items():
        fields = ("sha256", "root_block", "size_bytes")
        put(checks, f"scene80_table_source_{key}", {field: catalog[key][field] for field in fields},
            {field: source[field] for field in fields})
    area = good["business_area"]
    npc = result["npc"]
    put(checks, "scene80_area_record", [good["table123_physical_line"], area["physical_line_1based"],
                                       area["alias"], area["owner_scene_ids"]],
        [npc["scene"]["source_line"], npc["area"]["source_line"], npc["area"]["alias"], npc["area"]["scene_ids"]])
    attempts = result["scene80"]["navigation_trace"]["attempts"]
    put(checks, "scene80_navigation_order", good["navigation"]["request_order_scene_relative"],
        [item["path"] for item in attempts])
    put(checks, "scene80_navigation_hashes",
        [item["sha256"] for item in good["navigation"]["member_sources_in_request_order"]],
        [item.get("source", {}).get("sha256") for item in attempts])
    put(checks, "scene80_navigation_trace_matches_components",
        [result["scene80"]["navigation"]["components"][item["path"]].get("status", "parsed") for item in attempts],
        [item["status"] for item in attempts])
    point = good["markers"]["still"]["native_ordinals"]["0"]
    put(checks, "scene80_marker", [point["xml_node_one_based"], point["xyz"]],
        [result["marker"]["point"]["node_number"], result["marker"]["point"]["position"]])
    height = good["height_at_still_native_ordinal_0"]
    actual_height = result["height"]["height"]
    put(checks, "scene80_height", height["height"], actual_height)
    checks["scene80_height"].update(absolute_tolerance=height["absolute_tolerance"],
                                   **{"pass": abs(height["height"] - actual_height) <= height["absolute_tolerance"]})
    for kind, frozen in good["business_area"]["refresh_key_1"].items():
        refresh = result[kind]
        record, = refresh["records"]
        raw_fields = record["raw_fields"]
        put(checks, f"scene80_{kind}_refresh",
            [frozen["physical_line_1based"], frozen["column_2_id"], frozen["column_6_quantity"],
             frozen["column_7_alias"], frozen["matched_markers"], frozen["sha256"], good["mark_xml"]["sha256"]],
            [record["first_line"], int(raw_fields[2]), int(raw_fields[6]), record["marker_alias"],
             len(record["markers"]), refresh["source_files"]["refresh"]["sha256"],
             refresh["source_files"]["marks"]["sha256"]])
    scene96 = result["scene96"]
    trace = scene96["navigation_trace"]
    put(checks, "scene96_navigation_attempts",
        [{"path": bad["navigation_first_required_path_scene_relative"], "status": "missing_component"}],
        trace["attempts"])
    put(checks, "scene96_present_but_skipped", [{"path": path, "present": True} for path in FIXED[1:]],
        trace["unattempted_fixed_paths"])
    put(checks, "scene96_unattempted_mesh_candidates", sorted(bad["listed_meshes_scene_relative"]),
        trace["unattempted_mesh_candidates"])
    put(checks, "scene96_mark_component", "parsed", scene96["components"]["mark"]["status"])


def verify(original):
    startup_raw, scenes_raw = PRELOAD_REFERENCE.read_bytes(), SCENE_REFERENCE.read_bytes()
    preload = json.loads(startup_raw)["scenes_in_table_order"]
    scenes = json.loads(scenes_raw)
    with tempfile.TemporaryDirectory(prefix="configured-scene-test-") as scratch:
        root = Path(scratch)
        archive, release = root / "configured.tar.gz", root / "world-resources.pyz"
        count, config_hashes, members = make_configured_archive(original, archive, preload, scenes)
        package = build_release(release, root / "second.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", str(release), str(archive)]
        services, replies = {}, {}
        for service in ENTRIES:
            print(f"Verifying {service} configured preload and resident queries.", file=sys.stderr, flush=True)
            checks = {}
            config = preload_checks(checks, command, preload, members, service, config_hashes)
            status, before, after = resident_queries(command, archive, service)
            explicit_checks(checks, status, after, scenes, service)
            put(checks, "queries_unchanged_after_detach", True, before == after)
            replies[service] = after
            services[service] = {"checks": checks, "configuration_sha256": config,
                                 "navigation_traces": {key: after[key]["navigation_trace"] for key in ("scene80", "scene96")}}
    cross_line = {}
    put(cross_line, "resident_payloads_equal", True, replies["world"] == replies["trade"])
    passed = all(check["pass"] for result in services.values() for check in result["checks"].values())
    return {"schema_version": 1, "scope": "offline_configured_resource_loader", "passed": passed and
            all(check["pass"] for check in cross_line.values()), "release": package, "input_members": count,
            "reference_sha256": {PRELOAD_REFERENCE.name: sha(startup_raw), "scene-process-reference": sha(scenes_raw)},
            "services": services, "cross_line_checks": cross_line}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    report = verify(parser.parse_args().archive.resolve())
    print(json.dumps(report, indent=2, allow_nan=False))
    raise SystemExit(0 if report["passed"] else 1)
