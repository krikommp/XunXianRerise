"""Compare both real startup configurations with the frozen scene 71 inputs."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_configured_scenes import ENTRIES, PAYLOAD, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check

REFERENCE = CATALOG.parent / "scene71-preload-refresh/reference.json"


def compare(result, reference, service, config_hashes):
    configuration = result["configuration"]
    launcher = reference["launches"][service]
    check(PAYLOAD + configuration["entry"] == launcher["entry"]
          and configuration["files"] == launcher["active_config_paths"]
          and config_hashes[ENTRIES[service]] == launcher["entry_sha256"],
          f"{service}: configuration input")
    type_settings = [{key: setting[key] for key in ("line", "value")} for setting in
                     configuration["server_type_settings"]]
    wanted_setting = launcher["common_branch_iSvrType_assignment"]
    check(type_settings == ([wanted_setting] if wanted_setting else []), f"{service}: active iSvrType setting")
    projection = result["preload_refresh"]
    wanted_host = (0, 1, "default_zero") if service == "world" else (9, 9, "ServerSet.iSvrType")
    host = projection["host_type"]
    check(host["status"] == "known" and (host["value"], host["server_index"], host["source"]) == wanted_host,
          f"{service}: effective host type {host!r}")

    actual, = projection["scenes"]
    expected = reference["scene"]
    route = "skipped_host_type" if service == "world" else "eligible_for_construction"
    check((actual["scene_id"], actual["scene_type"], actual["scene_row"], actual["native_route"],
           actual["required_host_type_raw"], actual["effective_area_ids"]) ==
          (71, 33, expected["line_1based"], route, expected["table_123_column_37_raw"], expected["effective_area_ids"]),
          f"{service}: scene row and native gate")
    check(actual["navigation"] == "loaded" and actual["marker_status"] == "loaded"
          and actual["missing_area_ids"] == [] and actual["original_area_ids"] == expected["effective_area_ids"],
          f"{service}: resident scene inputs")
    for field in ("size_bytes", "sha256"):
        check(actual["marker_source"][field] == reference["marker_source"][field], f"{service}: mark {field}")
    nav = result["scenes"]["71"]["navigation"]
    check(nav["requests"] == ["area/height.float", "area/recttree.drt", "area/sitelist.txt",
                              "area/02020.dnm", "area/relation.dar"], f"{service}: navigation load order")
    timing = actual["copy_scene_timing"]
    check(timing["status"] == "loaded" and timing["path"] == "etc/define.txt"
          and timing["raw"] == "60" and timing["milliseconds"] == 60000, f"{service}: copy scene table 23")
    totals = {}
    for region, expected_region in zip(actual["areas"], reference["areas_in_effective_order"], strict=True):
        for field in ("area_id", "physical_line", "alias"):
            check(region[field] == expected_region[field], f"{service}: effective area {field}")
        for kind, observed in region["refresh"].items():
            wanted = expected_region["refresh"][kind]
            where = f"{service}, area {region['area_id']}, {kind}"
            for field in ("logical_path", "status"):
                check(observed[field] == wanted[field], f"{where}: {field}")
            if observed["status"] == "present":
                for field in ("root_block", "size_bytes", "sha256"):
                    check(observed["source"][field] == wanted[field], f"{where}: {field}")
                for field in ("keyed_records", "candidate_occurrences", "rows"):
                    check(observed[field] == wanted[field], f"{where}: {field}")
                entry = totals.setdefault(kind, {"keyed_records": 0, "candidate_occurrences": 0})
                for field in entry:
                    entry[field] += observed[field]
    check(totals == reference["totals_by_kind"], f"{service}: scene refresh totals")
    witness = reference["witness"]
    query, = result["queries"]
    row, = query["records"]
    marker, = row["markers"]
    candidate, = row["templates"]["candidates"]
    check(row["first_line"] == witness["physical_line"]
          and all(row["raw_fields"][int(column)] == value for column, value in witness["row_cells_0_based"].items())
          and candidate["status"] == "found" and candidate["id"] == 7003
          and candidate["definition"]["line"] == witness["template"]["line"]
          and candidate["appearance"]["status"] == "found" and candidate["appearance"]["id"] == 577,
          f"{service}: NPC refresh witness")
    check(marker["node_number"] == witness["point"]["node_number_one_based"]
          and marker["pos_raw"] == witness["point"]["pos_raw"]
          and marker["position"] == witness["point"]["xyz"] and marker["yaw_raw"] == witness["point"]["yaw_raw"],
          f"{service}: NPC marker witness")
    return {"host": host, "route": route, "scene": actual, "navigation": nav,
            "totals": totals, "npc_witness": {"template_id": 7003, "appearance_id": 577, "position": marker["position"]}}


def verify(archive):
    reference = json.loads(REFERENCE.read_bytes())
    with tempfile.TemporaryDirectory(prefix="scene71-preload-") as temporary:
        root = Path(temporary)
        fixture, release = root / "preload.tar.gz", root / "world-resources.pyz"
        count, hashes, _ = make_configured_archive(archive, fixture, [reference["scene"]], None, preload_marks=[71])
        package = build_release(release, root / "second.pyz")
        services = {}
        for service in ENTRIES:
            argv = [*ISOLATED_PYTHON, "-X", "utf8", str(release), str(fixture), "boot",
                    "--from-config", "--service", service, "--preload-refresh", "71", "--main-id", "123",
                    "--dynamic-id", "22", "--refresh-templates", "--query", "71", "2127", "npc", "1"]
            run = subprocess.run(argv, capture_output=True, timeout=180)
            check(run.returncode == 0, f"{service}: boot failed: {run.stderr.decode(errors='replace')}")
            services[service] = compare(json.loads(run.stdout), reference, service, hashes)
    world, trade = (services[service] for service in ("world", "trade"))
    shared = ("scene", "navigation", "totals", "npc_witness")
    for field in shared:
        if field == "scene":
            check({key: value for key, value in world[field].items() if key != "native_route"} ==
                  {key: value for key, value in trade[field].items() if key != "native_route"}, "shared scene inputs")
        else:
            check(world[field] == trade[field], f"shared {field}")
    return {"input_members": count, "release": package, "services": services}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
