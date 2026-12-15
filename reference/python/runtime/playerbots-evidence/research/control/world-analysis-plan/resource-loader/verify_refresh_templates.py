"""Verify refresh templates through both configured scene processes and the boot CLI."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, SCENE_REFERENCE, make_configured_archive, resident_queries
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


EXPECTED = {
    "npc": (82, 6110, 63, 3522, 4289, "object/cha_list.txt",
            "e5ff732cae2b2cc4a1c83bfd13a9a3d646ab1f8f08b83deae81f10d08620e218",
            ("陈大善人", "12", "21", "1", "3585")),
    "still": (87, 4001, 68, 4322, 593, "object/still_list.txt",
              "f565be2c49701d506e857f9b70d07548d537c5281a9c19ca78faef044adb048c",
              ("鸟窝", "3", "779", "4", "1001", "1")),
}
APPEARANCE_PATH = "object/cha_pic.txt"
APPEARANCE_REFERENCE = CATALOG.parent / "npc-refresh-appearance/reference.json"
MARK_SEQUENCE = CATALOG.parent / "refresh-mark-sequence"
SAMPLE_REPLIES = ("npc", "npc_multi", "still")
STILL_ATTR_PATH = "object/still_atb.txt"
STILL_ATTR_SHA = "647286353aaf8e1be0568136c585f418ae487aca22dfb43d441210d5b106482b"


def check_reply(reply, kind):
    table_id, key, index_line, root_block, line, path, digest, values = EXPECTED[kind]
    table = reply["template_table"]
    member, = table["members"]
    check((table["table_id"], table["registration"]["index_line"], member["root_block"], member["sha256"])
          == (table_id, index_line, root_block, digest), f"{kind} template provenance differs")
    record, = reply["records"]
    templates = record["templates"]
    row, = templates["candidates"]
    target = row["definition"]
    check(templates["column"] == 2 and templates["raw"] == str(key) and
          (row["id"], row["status"], target["path"], target["line"]) == (key, "found", path, line),
          f"{kind} template row differs")
    check(tuple(field["raw"] for field in target["fields"].values()) == values, f"{kind} template fields differ")
    return {"table_id": table_id, "template_id": key, "line": line, "member_sha256": digest,
            "matched_markers": len(record["markers"])}


def check_appearance(reply, reference, sample):
    table = reply["appearance_table"]
    member, = table["members"]
    declared = reference["table_index"]["83"]
    frozen_member = reference["members"][APPEARANCE_PATH]
    check(table["table_id"] == 83 and table["registration"]["index_line"] == declared["line"]
          and table["registration"]["key_column"] == declared["key_column"]
          and member["path"] == APPEARANCE_PATH
          and all(member[field] == value for field, value in frozen_member.items()), "appearance table provenance differs")
    record, = reply["records"]
    check(record["first_line"] == sample["line"] and len(record["markers"]) == sample["matching_markers"]
          and all(record["raw_fields"][int(col)] == value for col, value in sample["cells"].items()),
          "NPC refresh witness differs")
    candidates = record["templates"]["candidates"]
    check(record["templates"]["raw"] == sample["cells"]["2"], "NPC candidate array differs")
    for observed, expected in zip(candidates, sample["candidates"], strict=True):
        template, appearance = observed["definition"], observed["appearance"]
        check(observed["status"] == "found" and observed["id"] == expected["key"]
              and template["line"] == expected["character"]["line"], "NPC candidate order or source row differs")
        expected_picture = expected["appearance"]
        check((appearance["status"], appearance["column"], appearance["id"], appearance["definition"]["path"],
               appearance["definition"]["line"]) ==
              ("found", 5, int(expected_picture["cells"]["1"]), APPEARANCE_PATH, expected_picture["line"]),
              "NPC appearance link differs")
        for field in template["fields"].values():
            column = str(field["column"])
            if column in expected["character"]["cells"]:
                check(field["raw"] == expected["character"]["cells"][column], "NPC template field differs")
        actual_picture = {str(field["column"]): field["raw"] for field in appearance["definition"]["fields"].values()}
        check(actual_picture == {col: value for col, value in expected_picture["cells"].items() if col != "1"},
              "NPC appearance fields differ")
    return {"refresh_key": reply["refresh_key"], "matched_markers": len(record["markers"]),
            "template_ids": [entry["id"] for entry in candidates],
            "appearance_ids": [entry["appearance"]["id"] for entry in candidates]}


def check_still_attributes(reply):
    table = reply["attributes_table"]
    member, = table["members"]
    check((table["table_id"], table["registration"]["index_line"], table["registration"]["key_column"],
           member["path"], member["root_block"], member["sha256"]) ==
          (86, 67, 1, STILL_ATTR_PATH, 4321, STILL_ATTR_SHA), "still attributes table origin differs")
    refresh, = reply["records"]
    candidate, = refresh["templates"]["candidates"]
    attributes = candidate["attributes"]
    definition = attributes["definition"]
    check((candidate["id"], attributes["column"], attributes["raw"], attributes["id"], attributes["status"],
           definition["path"], definition["line"]) ==
          (4001, 2, "3", 3, "found", STILL_ATTR_PATH, 4), "still attributes link differs")
    check(definition["fields"] == {
        "name": {"column": 0, "raw": "小"},
        "footprint": {"column": 2, "raw": "0.5"},
        "skills": {"column": 3, "raw": ""},
    } and attributes["footprint"] == {"status": "from_attribute", "value": 0.5}, "still footprint differs")
    return {"table_id": 86, "attributes_id": 3, "line": 4, "footprint": 0.5, "member_sha256": STILL_ATTR_SHA}


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def load_mark_sequence():
    reference = json.loads((MARK_SEQUENCE / "reference.json").read_bytes())
    raw = (MARK_SEQUENCE / "points.jsonl").read_bytes()
    expected = reference["point_file"]
    check(len(raw) == expected["size_bytes"] and _hash(raw) == expected["sha256"],
          "frozen marker sequence digest differs")
    fields = reference["point_fields"]
    points = [dict(zip(fields, json.loads(line), strict=True)) for line in raw.splitlines()]
    check(len(points) == expected["rows"], "frozen marker sequence row count differs")
    return reference, points


def check_mark_sequence(replies, reference, points, marker_groups=None):
    summary = {}
    point_fields = ("node_number", "pos_raw", "position", "yaw_raw", "type_raw")
    frozen_fields = ("xml_node", "pos_raw", "xyz", "yaw_raw", "type_raw")
    for label, sample in zip(SAMPLE_REPLIES, reference["samples_in_order"], strict=True):
        reply = replies[label]
        kind, key = sample["kind"], sample["refresh_key"]
        alias, count = sample["marker_alias_raw"], sample["matched_marker_count"]
        where = f"{kind} refresh {key}"
        check((reply["refresh_kind"], reply["refresh_key"], reply["scene"]["id"], reply["area"]["id"],
               reply["area"]["alias"], reply["scene"]["source_line"], reply["area"]["source_line"]) ==
              (kind, key, reference["scene_id"], reference["area_id"], reference["area_alias"],
               reference["scene_row_physical_line"], reference["area_row_physical_line"]), f"{where}: row owner")
        sources = reply["source_files"]
        member = sample["refresh_member"]
        check(reply["refresh_path"] == member and "resource/scn/" + reply["mark_path"] == reference["mark"]["member"],
              f"{where}: resource paths")
        for actual, expected in ((sources["refresh"], reference["members"][member]),
                                 (sources["marks"], reference["mark"])):
            check(all(actual[field] == expected[field] for field in ("size_bytes", "sha256")),
                  f"{where}: resource digest")
        row, = reply["records"]
        cells = row["raw_fields"]
        raw = (json.dumps(cells, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
        check(row["first_line"] == sample["physical_line"] and _hash(raw) == sample["raw_row_ascii_json_sha256"],
              f"{where}: full source row")
        check((cells[6], row["marker_alias"], row["templates"]["raw"]) ==
              (sample["count_raw"], alias, sample["template_raw"]), f"{where}: count, alias and templates")
        candidates = row["templates"]["candidates"]
        check([(item["raw"], item["id"]) for item in candidates] ==
              list(zip(sample["template_tokens_in_order"], sample["template_keys_in_order"], strict=True)),
              f"{where}: candidate order")
        expected_points = [point for point in points if (point["kind"], point["refresh_key"]) == (kind, key)]
        check(len(row["markers"]) == len(expected_points) == count, f"{where}: number of matches")
        for index, (point, expected) in enumerate(zip(row["markers"], expected_points, strict=True)):
            check(index == expected["match_index"] and point["alias"] == alias
                  and tuple(point[field] for field in point_fields) == tuple(expected[field] for field in frozen_fields),
                  f"{where}: XML point {index}")
        if marker_groups is not None:
            ordinals = marker_groups[alias]
            expected_ordinals = [None, *reversed(row["markers"]), None]
            for index, (result, point) in enumerate(zip(ordinals, expected_ordinals, strict=True), start=-1):
                check(result == {"scene_id": reference["scene_id"], "alias": alias, "index": index,
                                 "count": count, "point": point}, f"{where}: native marker ordinal {index}")
        summary[label] = {"points_xml_order": count, "count_raw": sample["count_raw"],
                          "templates": sample["template_keys_in_order"]}
    return summary


def check_first_dispatch(replies, reference, points, samples):
    summary = {}
    expected_first = {"npc": [2456.36, 3.99891, 1339.14], "npc_multi": [2442.91, 3.77725, 1387.73],
                      "still": [2434.85, 6.08662, 1415.09]}
    expected_navigation = {
        "npc": ("0xa300000000327858", (2456, 1338, 2), 270),
        "npc_multi": ("0xa300000000327099", (2442, 1386, 2), 180),
        "still": ("0xa340000000c96a84", (2434, 1415, 1), 180),
    }
    for sample, (label, kind, key, draws) in zip(reference["samples_in_order"], samples, strict=True):
        report = replies[label]
        check((report["scope"], report["scene_id"], report["area_id"], report["refresh_kind"], report["refresh_key"]) ==
              ("offline_first_dispatch_inputs", 80, 980, kind, key), f"{label}: dispatch scope")
        row, = report["records"]
        count = int(sample["count_raw"])
        check(row["physical_line"] == sample["physical_line"] and row["configured_count_raw"] == sample["count_raw"]
              and row["status"] == "dispatch_inputs" and len(row["attempts"]) == count, f"{label}: dispatch count")
        matching = [point for point in points if (point["kind"], point["refresh_key"]) == (kind, key)]
        expected_ordinals = [*range(1, count), 0]
        templates = sample["template_keys_in_order"]
        for index, (attempt, ordinal, value) in enumerate(zip(row["attempts"], expected_ordinals, draws, strict=True)):
            wanted = matching[-1 - ordinal]
            slot = value % len(templates)
            args = {"area_id": 980, "template_id": templates[slot], "marker_alias": sample["marker_alias_raw"],
                    "marker_index": ordinal, "distance": 0, "object_alias": "hr_helpnpc" if label == "npc" else None}
            if kind == "npc":
                args["literal_marker_position"] = False
            marker = attempt["source_marker"]
            check(attempt["candidate_slot"] == slot and attempt["template_status"] == "found"
                  and attempt["arguments"] == args and attempt["selected_marker_ordinal"] == ordinal
                  and (marker["node_number"], marker["pos_raw"], marker["position"], marker["yaw_raw"]) ==
                      (wanted["xml_node"], wanted["pos_raw"], wanted["xyz"], wanted["yaw_raw"]),
                  f"{label}: attempt {index}")
        first = row["attempts"][0]
        check(first["source_marker"]["position"] == expected_first[label], f"{label}: first point independently witnessed")
        nav = first["marker_navigation"]
        nav_id, rectangle, yaw = expected_navigation[label]
        check(nav["status"] == "rectangle_bound" and nav["navigation_id"] == nav_id and nav["portal_yaw"] == yaw
              and tuple(nav["rectangle"][field] for field in ("x", "z", "width")) == rectangle
              and nav["rectangle"]["state"] == 1
              and nav["portal_xz"] == [nav["marker_xyz_float32"][0], nav["marker_xyz_float32"][2]],
              f"{label}: nonpositive-distance navigation binding")
        if label == "npc":
            check(nav["marker_xyz_float32"] == [2456.360107421875, 3.9989099502563477, 1339.1400146484375]
                  and abs(nav["terrain_height_at_portal_xz"] - 3.986194) < 1e-6,
                  f"{label}: conditional terrain height at the marker position")
        summary[label] = {"attempts": count, "first_arguments": first["arguments"],
                          "first_source_marker_xyz": expected_first[label], "first_marker_navigation": nav}
    return summary


def npc_placement_cases():
    origin = [2456, 1339]
    edge_a, edge_b = [2455, 1338], [2455, 1340]
    all_cells = [[x, z] for x in range(2452, 2461) for z in range(1335, 1344)]
    return [
        ("empty", {}, None),
        ("one", {"counts": [{"cell": origin, "count": 1}]}, None),
        ("four", {"counts": [{"cell": origin, "count": 4}], "marked": [edge_a, edge_b]}, None),
        ("retry", {"marked": [origin, edge_b], "line_rejections": [edge_a]}, None),
        ("exhausted_register", {"marked": all_cells}, 42),
        ("exhausted_fail", {"marked": all_cells}, -1),
    ]


def check_npc_placement(replies):
    original = [2456.360107421875, 1339.1400146484375]
    expected = {
        "empty": ("found", original, 3.986194, 1),
        "one": ("found", [2456.75, 1339.25], 3.991250, 1),
        "four": ("found", [2456.25, 1338.25], 4.011250, 4),
        "retry": ("found", [2456.25, 1338.25], 4.011250, 4),
        "exhausted_register": ("exhausted", original, 3.986194, 81),
        "exhausted_fail": ("exhausted", original, 3.986194, 81),
    }
    prefix = [[2456, 1339], [2455, 1338], [2455, 1340], [2456, 1338]]
    for label, (status, xz, height, count) in expected.items():
        reply = replies[label]
        placement = reply["placement"]
        cells = [row["cell"] for row in placement["checked_cells"]]
        check(reply["scope"] == "offline_npc_free_point" and placement["status"] == status
              and placement["xz"] == xz and abs(placement["terrain_y"] - height) < 1e-6
              and placement["space_cell"] == list(map(int, xz))
              and placement["navigation_id"] == "0xa300000000327858"
              and len(set(map(tuple, cells))) == len(cells) == count
              and cells[:len(prefix)] == prefix[:count], f"{label}: nearest-point replay")
    check(replies["retry"]["placement"]["added_marks"] == [[2455, 1338]], "failed line records occupied cell")
    check(replies["exhausted_register"]["placement"]["registration"] ==
          {"status": "dummy_id_saved", "dummy_type": 2, "dummy_id": 42}, "unchanged position can enter registration")
    check(replies["exhausted_fail"]["placement"]["registration"] ==
          {"status": "dummy_failed", "dummy_type": 2, "build_result": -7}, "dummy failure build status")
    return replies


def verify(original):
    scenes = json.loads(SCENE_REFERENCE.read_bytes())
    appearance = json.loads(APPEARANCE_REFERENCE.read_bytes())
    mark_reference, points = load_mark_sequence()
    marker_groups = [(item["marker_alias_raw"], item["matched_marker_count"])
                     for item in mark_reference["samples_in_order"]]
    dispatch_samples = [(label, sample["kind"], sample["refresh_key"], list(range(int(sample["count_raw"]))))
                        for label, sample in zip(SAMPLE_REPLIES, mark_reference["samples_in_order"], strict=True)]
    multi_key = int(appearance["multi_refresh"]["cells"]["0"])
    with tempfile.TemporaryDirectory(prefix="refresh-template-test-") as directory:
        root = Path(directory)
        archive, release = root / "configured.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(original, archive, [], scenes)
        package = build_release(release, root / "second.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", str(release), str(archive)]
        reports = {}
        dispatch_reports = {}
        placement_reports = {}
        for service, entry in ENTRIES.items():
            status, before, after = resident_queries(command, archive, service, refresh_templates=True,
                                                     extra_npc_key=multi_key, marker_groups=marker_groups,
                                                     dispatch_samples=dispatch_samples, placement_samples=npc_placement_cases())
            check(status["configuration"] == entry and status["scenes"]["80"]["state"] == "ready", service + " startup")
            check(before == after, service + " queries changed after archive detach")
            reports[service] = {kind: check_reply(after[kind], kind) for kind in EXPECTED}
            reports[service]["npc_appearance"] = check_appearance(after["npc"], appearance, appearance["single_refresh"])
            reports[service]["npc_multi"] = check_appearance(after["npc_multi"], appearance, appearance["multi_refresh"])
            reports[service]["still_attributes"] = check_still_attributes(after["still"])
            reports[service]["mark_sequences"] = check_mark_sequence(after, mark_reference, points, after["marker_groups"])
            dispatch_reports[service] = check_first_dispatch(after["first_dispatch"], mark_reference, points,
                                                            dispatch_samples)
            placement_reports[service] = check_npc_placement(after["npc_free_point"])
        check(reports["world"] == reports["trade"], "configured template results differ across lines")
        check(dispatch_reports["world"] == dispatch_reports["trade"], "first dispatch differs across lines")
        check(placement_reports["world"] == placement_reports["trade"], "NPC placement differs across lines")
        run = subprocess.run([*command, "boot", "--from-config", "--main-id", "123", "--dynamic-id", "22",
                              "--refresh-templates", "--query", "80", "980", "npc", "1",
                              "--query", "80", "980", "still", "1", "--query", "80", "980", "npc", str(multi_key)],
                             capture_output=True, check=True, timeout=180)
        result = json.loads(run.stdout)
        npc, still, multi = result["queries"]
        boot = {"npc": check_reply(npc, "npc"), "still": check_reply(still, "still"),
                "npc_appearance": check_appearance(npc, appearance, appearance["single_refresh"]),
                "npc_multi": check_appearance(multi, appearance, appearance["multi_refresh"]),
                "still_attributes": check_still_attributes(still)}
        boot["mark_sequences"] = check_mark_sequence(dict(zip(SAMPLE_REPLIES, (npc, multi, still), strict=True)),
                                                       mark_reference, points)
        check(boot == reports["world"], "boot and resident template results differ")
    return {"input_members": count, "release": package, "services": reports,
            "first_dispatch": dispatch_reports,
            "npc_free_point": placement_reports,
            "resident_marker_ordinal_comparisons_per_line_per_pass": sum(count + 2 for _, count in marker_groups),
            "boot_matches_resident": True, "queries_unchanged_after_archive_detach": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
