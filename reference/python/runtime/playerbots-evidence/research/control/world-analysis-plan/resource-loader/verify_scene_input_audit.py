"""Verify full scene input audit reports against independent archive paths and startup routing."""

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path

from verify_configured_preload import REFERENCE as ROUTING
from verify_configured_scenes import ENTRIES, FIXED, PRELOAD_REFERENCE
from verify_resource_app import CATALOG, check


SCENE_PREFIX = "resource/scn/"
GAPS = CATALOG.parent / "scene-missing-members-reference/reference.json"


def verify_gap_reference(world, trade, missing):
    expected = json.loads(GAPS.read_bytes())
    references = {row["directory"]: row for row in expected["directories"]}
    check({row["directory"] for row in missing} == references.keys(), "raw archive missing-directory set")
    for directory, original in references.items():
        data = world["directories"][directory]
        check(data["members"] == original["regular_count"] and data["fixed_paths"] == original["fixed_regular_members"],
              f"{directory}: sparse input inventory")
        if not original["fixed_regular_members"]["mark.xml"]:
            check(data["direct_mark_read"] == {"path": "mark.xml", "status": "missing_directory"},
                  f"{directory}: direct mark request")
        for row in original["scene_rows"]:
            scene_id = str(row["scene_id"])
            for line, audit in (("world", world), ("trade", trade)):
                actual = audit["scenes"][scene_id]
                wanted = row["explicit_mode0_by_host"][line]
                status = data["read"]["reason"] if actual["native_route"] == "eligible_for_construction" else actual["native_route"]
                check(actual["table_line"] == row["physical_line_1based"]
                      and actual["required_host_type"] == row["required_host_type"]
                      and not actual["default_preload"] and status == wanted["status"],
                      f"{line} scene {scene_id}: gap routing")


def verify(world, trade):
    routes = json.loads(ROUTING.read_bytes())["routes_if_blank_is_zero"]
    nav = {row["scene_id"]: row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]}
    for service, report in (("world", world), ("trade", trade)):
        selected = [int(key) for key, row in report["scenes"].items() if row["default_preload"]]
        check(report["configuration"] == ENTRIES[service] and selected == routes[service]["scene_ids_in_table_order"],
              f"{service}: active entry or preload order changed")
    check(world["directories"] == trade["directories"], "same configured root produced different scene reads")
    by_directory = defaultdict(list)
    for scene_id, row in world["scenes"].items():
        by_directory[row["directory"]].append(int(scene_id))
    check(set(by_directory) == world["directories"].keys() and set(world["scenes"]) == set(trade["scenes"]),
          "incomplete scene-to-directory grouping")
    with CATALOG.open(encoding="utf-8-sig", newline="") as stream:
        records = csv.reader(stream, delimiter="\t")
        next(records)
        sources = defaultdict(dict)
        for path, size, digest, *_ in records:
            if path.startswith(SCENE_PREFIX):
                directory, _, member = path.removeprefix(SCENE_PREFIX).partition("/")
                sources[directory][member] = (int(size), digest)
    missing, success, mesh_requests = [], 0, 0
    for directory, data in world["directories"].items():
        source = sources[directory]
        check(data["scene_ids"] == by_directory[directory] and data["members"] == len(source),
              f"{directory}: archive members or scene aliases")
        check(data["fixed_paths"] == {path: path in source for path in (*FIXED, "mark.xml")},
              f"{directory}: fixed path presence")
        read = data["read"]
        if "area/height.float" not in source:
            reason = "missing_component" if source else "missing_directory"
            check((read["status"], read["path"], read["reason"], read["attempts"]) ==
                  ("resource_load_failed", "area/height.float", reason, [{"path": "area/height.float", "status": reason}]),
                  f"{directory}: first missing dependency")
            missing.append({"directory": directory, "scene_ids": data["scene_ids"], "reason": reason,
                            "mark_present": data["fixed_paths"]["mark.xml"]})
            continue
        check(read["status"] == "resources_loaded", f"{directory}: archived resource set did not load")
        paths = [entry["path"] for entry in read["attempts"]]
        check(paths[-1] == "mark.xml" and paths[:-1] == read["navigation_requests"]
              and paths[:3] == list(FIXED[:3]) and paths[-2] == FIXED[-1]
              and all(path.startswith("area/") and path.endswith(".dnm") for path in paths[3:-2]),
              f"{directory}: mode-0 load order")
        for entry in read["attempts"]:
            resource = entry["source"]
            check((resource["size_bytes"], resource["sha256"]) == source[entry["path"]], f"{directory}: read source bytes")
        for scene_id in data["scene_ids"]:
            if scene_id in nav:
                check(paths[3:-2] == [f"area/{name}" for name in nav[scene_id]["dnm_request_order"]],
                      f"startup scene {scene_id}: ordered navigation meshes")
        mesh_requests += len(paths[3:-2])
        success += 1
    check((len(world["scenes"]), success, len(missing), mesh_requests) == (389, 198, 16, 927), "archive audit totals")
    verify_gap_reference(world, trade, missing)
    return {"passed": True, "scene_ids": len(world["scenes"]), "directories": len(world["directories"]),
            "resource_sets_loaded": success, "named_mesh_requests": mesh_requests, "missing": missing}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    parser.add_argument("trade", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.world.read_text(encoding="utf-8-sig")),
                            json.loads(args.trade.read_text(encoding="utf-8-sig"))), indent=2))
