"""Verify an original area-entry observation using independently frozen scene data."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


REFERENCE = CATALOG.parent / "scene177-region-reference/reference.json"
ROUTING = CATALOG.parent / "preload-line-routing/reference.json"


def verify(archive):
    expected = json.loads(REFERENCE.read_bytes())
    area = expected["business_region_mark"]
    scene_id, area_id, actor_id = 177, area["business_area_id"], 42
    selected = json.loads(ROUTING.read_bytes())["routes_if_blank_is_zero"]["world"]["scene_ids_in_table_order"]
    scenes = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    preload = [scene for scene in scenes if scene["scene_id"] in selected]
    samples = [expected["positions"][name] for name in ("outside", "inside", "inside")]
    positions = [{"x": item["xyz_ground"][0], "z": item["xyz_ground"][2], "candidate": item["business_area_id"]}
                 for item in samples]
    unmatched = {"op": "area-entry-fixture", "scene_id": scene_id, "area_id": area_id, "test_actor_id": actor_id,
                 "positions": [{**positions[0], "candidate": area_id}]}
    requests = [{"op": "mark-regions", "scene_id": scene_id}, unmatched,
                {**unmatched, "positions": positions}, {"op": "shutdown"}]
    with TemporaryDirectory(prefix="resident-area-entry-") as path:
        root = Path(path)
        fixture, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(archive, fixture, preload, None, preload_marks=selected)
        release_info = build_release(release, root / "repeat.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, fixture.name, "serve-scenes",
                   "--from-config", "--service", "world", "--configured-preload"]
        process = subprocess.run(command, cwd=root, input="".join(json.dumps(row) + "\n" for row in requests),
                                 capture_output=True, encoding="utf-8", check=True, timeout=240)
    startup, inventory, rejected, replay, shutdown = map(json.loads, process.stdout.splitlines())
    check(startup["state"] == "ready" and startup["configuration"] == ENTRIES["world"]
          and [row["scene_id"] for row in startup["resource_instances"]] == selected, "default world startup")
    check(all(reply["ok"] for reply in (inventory, rejected, replay, shutdown))
          and shutdown["result"] == {"state": "stopped"}, "resident request or shutdown failed")
    raw = inventory["result"]
    source, = raw["sources"]
    check(all(source[field] == expected["scene"]["members"]["mark.xml"][field]
              for field in ("origin", "sha256", "size_bytes")), "archive mark source")
    region, = raw["regions"]
    check((region["index"], region["area_id"], region["type"], region["area_row"]["line"]) ==
          (area["xml_record_index_0based"], area_id, area["type_raw"],
           expected["table_121_and_slot_8"]["physical_line_1based"]), "area record and registered row")
    check([(point["raw_position"], point["position"]) for point in region["points"]] ==
          [(point["pos_raw"], point["xyz"]) for point in area["vertices_in_xml_order"]], "ordered mark vertices")
    trace = replay["result"]
    calls = trace["callbacks"]
    expected_instance = next(row["instance_id"] for row in startup["resource_instances"] if row["scene_id"] == scene_id)
    check(trace["area"] == region and calls == [{"instance_id": expected_instance, "area_id": area_id,
                                                "test_actor_id": actor_id}], "one callback with instance, area and actor")
    events = [(row["state"], row["geometry_checked"], row["member_area_id"], row["callback_count"])
              for row in trace["steps"]]
    check(events == [("outside", True, None, 0), ("entered", True, area_id, 1), ("already_in_area", False, area_id, 1)]
          and [[row["x"], row["height"], row["z"]] for row in trace["steps"]] ==
          [sample["xyz_ground"] for sample in samples], "height, transition or deduplication changed")
    check(not rejected["result"]["callbacks"] and rejected["result"]["steps"][0]["state"] == "candidate_mismatch"
          and rejected["result"]["steps"][0]["member_area_id"] is None, "outside point accepted a spoofed region")
    return {"passed": True, "input_members": count, "release": release_info, "scene_id": scene_id,
            "archive_mark": source, "archived_slot_8": expected["table_121_and_slot_8"]["enter_slot"],
            "trace": trace, "outside_candidate": rejected["result"]["steps"][0]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
