"""Compare a packaged scene resource report with the independent archive witnesses."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


REFERENCE = CATALOG.parent / "scene71-export-reference/reference.json"
HEIGHT = "area/height.float"
RECTANGLES = "area/recttree.drt"
RELATIONS = "area/relation.dar"
MARK = "mark.xml"
MESH = "area/02020.dnm"


def compare(report, reference, heights):
    scene = reference["scene"]
    check(report["configuration"] == ENTRIES["trade"] and report["entry"]["scene_id"] == scene["scene_id"]
          and report["entry"]["directory"] == scene["directory"]
          and report["world_root"] == ENTRIES["trade"].split("/debugS/")[0]
          and report["request_order"] == scene["load_order"], "configured scene and read order")
    for path, source in reference["members"].items():
        check(all(report["sources"][path][key] == source[key] for key in ("origin", "size_bytes", "sha256")),
              f"{path}: original member")
    site = reference["sitelist"]
    check((report["sitelist_lines_raw"], report["sites"], report["trailer"]) ==
          (site["lines_raw"], site["sites"], site["trailer"]), "site records")
    check(report["components"][MARK]["marker_nodes"] == reference["mark"]["marker_value_nodes"]
          and report["components"][RECTANGLES]["nodes"] == reference["recttree"]["records"]
          and report["components"][RELATIONS]["directed_edges"] == reference["relations"]["ordered_pairs"],
          "component counts")
    samples = report["samples"]
    height_cells = [row for row in samples if row["member"] == HEIGHT and row.get("state") == "loaded"]
    for actual, frozen in zip(height_cells, heights, strict=True):
        check((actual["xz"], actual["sample_index"], actual["byte_offset"], actual["f32_le_hex"], actual["height"]) ==
              (frozen["world_xz"], frozen["sample_index"], frozen["byte_offset"], frozen["float32_le_hex"], frozen["height"]),
              "height sample and original bytes")
    missing, = [row for row in samples if row.get("state") == "tile_missing"]
    check(missing["xz"] == [0, 0], "missing height tile")
    interp, = [row for row in samples if row.get("interpolation") == "bilinear"]
    check(interp["height"] == reference["height"]["interpolated_at_marker_xz"], "bilinear height")
    rectangles = [row for row in samples if row["member"] == RECTANGLES]
    for actual, frozen in zip(rectangles, reference["recttree"]["samples"], strict=True):
        check((actual["index"], actual["state"]) == (frozen["row_ordinal"], frozen["state_byte"])
              and all(actual[key] == frozen[key] for key in ("xz", "width", "area_id_hex", "byte_offset", "trailing_byte")),
              "rectangle node")
    relations = [row for row in samples if row["member"] == RELATIONS]
    for actual, frozen in zip(relations, (reference["relations"]["first"], reference["relations"]["reverse_of_first"]),
                              strict=True):
        check(actual["byte_offset"] == frozen["byte_offset"]
              and actual["endpoints_hex"] == [frozen["from_id_hex"], frozen["to_id_hex"]], "directed relation row")
    face, = [row for row in samples if row["member"] == MESH]
    check(face["face_index"] == 0 and face["face_byte_offset"] == reference["mesh"]["faces_ordinal_0"]["byte_offset"]
          and face["slots_byte_offset"] == reference["mesh"]["neighbors_ordinal_0"]["byte_offset"]
          and face["vertex_indices"] == reference["mesh"]["faces_ordinal_0"]["value"]
          and [slot["raw_target"] for slot in face["neighbor_slots"]] == reference["mesh"]["neighbors_ordinal_0"]["value"],
          "triangle and raw slots")
    marks = [row for row in samples if row["member"] == MARK]
    for actual, frozen in zip(marks, reference["mark"]["samples"].values(), strict=True):
        check(actual["node_number"] == frozen["xml_node_number_one_based"]
              and actual["raw_fields"] == frozen["ordered_children"]
              and all(actual[key] == frozen[key] for key in ("position", "pos_raw", "yaw_raw", "type_raw",
                                                             "same_alias_node_count", "native_reverse_ordinal")),
              "marker order and parsed position")
    bindings = report["relation_bindings"]
    check(len(bindings["relations"]) == reference["relations"]["ordered_pairs"]
          and bindings["sites"][0]["mesh_id"] == "02020" and bindings["sites"][0]["mesh_key_hex"] == "0x02200000",
          "relation and mesh-key counts")
    forward = bindings["relations"][0]
    reverse = bindings["relations"][reference["relations"]["reverse_of_first"]["row_ordinal"]]
    check(forward["from"] == reverse["to"] and forward["to"] == reverse["from"]
          and forward["from"]["kind"] == "triangle" and forward["from"]["face_index"] == 65
          and forward["from"]["face_in_link_list"]
          and forward["to"]["kind"] == "rectangle" and forward["to"]["state"] == "resolved",
          "bidirectional triangle/rectangle binding")


def verify(original):
    reference = json.loads(REFERENCE.read_bytes())
    scene = reference["scene"]
    preload = [{"scene_folder": scene["directory"], "scene_id": scene["scene_id"], "dnm_request_order": ["02020.dnm"]}]
    heights = reference["height"]["samples"] + reference["height"]["axis_order_control"]
    flags = [item for sample in heights for item in ("--height-cell", *map(str, sample["world_xz"]))]
    flags.extend(("--height-cell", "0", "0", "--height-at", "596.922", "631.924"))
    for sample in reference["recttree"]["samples"]:
        flags.extend(("--rect-node", str(sample["row_ordinal"])))
    flags.extend(("--mesh-face", "02020", "0", "--bind-relations", "--relation", "0", "--relation",
                  str(reference["relations"]["reverse_of_first"]["row_ordinal"])))
    for sample in reference["mark"]["samples"].values():
        flags.extend(("--mark-node", str(sample["xml_node_number_one_based"])))
    with tempfile.TemporaryDirectory(prefix="scene-resource-witnesses-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(original, archive, preload, None, preload_marks=[scene["scene_id"]])
        package = build_release(release, root / "second.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "scene-resource-report",
                   str(scene["scene_id"]), "--from-config", "--service", "trade", *flags]
        run = subprocess.run(command, cwd=root, capture_output=True, timeout=120)
        check(run.returncode == 0, run.stderr.decode("utf-8", errors="replace"))
        report = json.loads(run.stdout)
        compare(report, reference, heights)
    return {"scope": "offline_scene_structure_acceptance", "input_members": count, "release": package,
            "scene_report": report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
