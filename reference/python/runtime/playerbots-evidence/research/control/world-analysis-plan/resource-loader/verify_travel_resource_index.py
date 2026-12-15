"""Check travel line queries against archived scene resources."""

import argparse
import csv
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_resident import run_case
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import build_release, check
from resource_mount import WorldResources, describe_member


WITNESSES = ("trans_nhxch_lbk", "trans_lbk_shtxch")


def resident_lines(request):
    lines = []
    for alias in WITNESSES:
        reply = request("travel-line", scene_id=1, alias=alias)
        check(reply["ok"], f"resident line {alias}: {reply}")
        lines.append(reply["result"])
    missing = request("travel-line", scene_id=1, alias="missing_fixture_alias")
    check(missing["ok"] and missing["result"]["lines"] == [], "missing line leaked another alias")
    return lines


def verify_resident(source):
    routes = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]
    selected = routes["world"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with TemporaryDirectory(prefix="resident-travel-lines-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "repeat.pyz")
        result = run_case(release, archive, "world", selected, None, None, after_detach=resident_lines)
    return {"input_members": count, "package": package, "scene_count": result["startup"]["ready_scenes"],
            "lines": result["detached_queries"]}


def table_rows(member):
    reader = csv.reader(io.StringIO(member.data.decode("gb18030"), newline=""), delimiter="\t")
    next(reader)
    rows = []
    while True:
        line = reader.line_num + 1
        fields = next(reader, None)
        if fields is None:
            return rows
        if fields:
            rows.append((line, fields))


def compare_mark_inventory(resources, report, scene_rows, aliases):
    directories = {}
    for _, row in scene_rows:
        directories.setdefault(row[0], []).append(int(row[1]))
    available = set(resources.names("scn"))
    inspected, matches = 0, {}
    for directory, scene_ids in directories.items():
        path = f"{directory}/mark.xml"
        if path not in available:
            continue
        member = resources.read("scn", path)
        root = ET.fromstring(member.data)
        check(root.tag == "Root" and root.find("./Mark/Lines") is not None, f"{path}: original mark line layout")
        inspected += 1
        source = describe_member(member)
        for index, line in enumerate(root.findall("./Mark/Lines/value")):
            alias = line.findtext("Alias", "")
            if alias in aliases:
                points = line.findall("./Points/value")
                matches.setdefault(alias, []).append((directory, scene_ids, index, len(points), source))
    actual = {alias: [(row["scene_dir"], row["scene_ids"], row["line_index"], row["point_count"], row["source"])
                      for row in hits] for alias, hits in report["matches"].items()}
    check(report["mark_files_inspected"] == inspected and not report["mark_errors"] and actual == matches,
          "original scene mark inventory, aliases and point counts")
    return inspected


def compare_reports(source, world, trade, resident):
    check(world["configuration"].endswith("/gzs_cfg1.txt") and trade["configuration"].endswith("/gzs_cfg9.txt"),
          "independent route configuration receipts")
    check({key: value for key, value in world.items() if key != "configuration"} ==
          {key: value for key, value in trade.items() if key != "configuration"}, "two lines disagree")
    check(world["status"] == "loaded", "travel index failed")
    with WorldResources(source, ("mb", "scn")) as resources:
        datasets = {table_id: resources.read("mb", path) for table_id, path in (
            (121, "scn/area_info.txt"), (123, "scn/scn_info.txt"),
            (125, "scn/travel_path.txt"), (130, "scn/travel_link.txt"),
        )}
        for table_id, member in datasets.items():
            loaded, = world["tables"][str(table_id)]["members"]
            check(loaded["sha256"] == describe_member(member)["sha256"], f"table {table_id} source")
        path_rows = table_rows(datasets[125])
        link_rows = table_rows(datasets[130])
        by_path = {int(row[1]): (line, row) for line, row in path_rows}
        directed_pairs = {}
        for actual, (line, row) in zip(world["paths"], path_rows, strict=True):
            check((actual["path_id"], actual["line"], actual["raw_cells"], actual["alias"]) ==
                  (int(row[1]), line, row, row[0]), f"table 125 row {line}")
        endpoint_disagreements = []
        for actual, (line, row) in zip(world["links"], link_rows, strict=True):
            path_ids, area_ids = (list(map(int, row[col].split("*"))) for col in (3, 5))
            start, end, price = map(int, (row[1], row[2], row[4]))
            key = int(row[0])
            check((actual["link_id"], actual["line"], actual["raw_cells"], actual["path_ids"], actual["area_ids"]) ==
                  (key, line, row, path_ids, area_ids), f"table 130 row {line}")
            directed_pairs.setdefault((start, end), []).append(
                {"link_id": key, "line": line, "price": price, "path_ids": path_ids})
            expected_endpoints = [start, end] == [area_ids[0], area_ids[-1]]
            check(actual["sequence_endpoints_match"] == expected_endpoints, f"link {key} endpoint check")
            if not expected_endpoints:
                endpoint_disagreements.append(key)
            for index, (path_id, leg) in enumerate(zip(path_ids, actual["legs"], strict=True)):
                path_line, path = by_path[path_id]
                actual_endpoints = list(map(int, path[8:10]))
                segment = area_ids[index:index + 2]
                check((leg["id"], leg["line"], leg["alias"], leg["registered_endpoints"], leg["endpoints_match"]) ==
                      (path_id, path_line, path[0], actual_endpoints, actual_endpoints == segment),
                      f"link {key}, path {path_id} reference")
        check(world["ordered_link_pairs"] == [
            {"from_area_id": pair[0], "to_area_id": pair[1], "selected": records[0], "registrations": records}
            for pair, records in directed_pairs.items()
        ], "first registration and physical order for repeated endpoints")

        inspected = compare_mark_inventory(resources, world["mark_lines"], table_rows(datasets[123]),
                                           {row[0] for _, row in path_rows if row[0]})
        member = resources.read("scn", "qy_zhongyuan/mark.xml")
        mark = ET.fromstring(member.data)
        resident_lines_by_alias = {receipt["alias"]: receipt for receipt in resident["lines"]}
        for alias in WITNESSES:
            (index, line), = ((index, line) for index, line in enumerate(mark.findall("./Mark/Lines/value"))
                             if line.findtext("Alias") == alias)
            expected_points = [(point.findtext("Pos"), point.findtext("Alias"), point.findtext("Param"))
                               for point in line.findall("./Points/value")]
            receipt = resident_lines_by_alias[alias]
            actual, = receipt["lines"]
            check(receipt["scene_id"] == 1 and receipt["sources"] == [describe_member(member)]
                  and actual["index"] == index
                  and [(point["pos_raw"], point["alias"], point["parameter"]) for point in actual["points"]] ==
                  expected_points, f"detached scene line {alias}: source, order and fields")
            sample, = (entry for entry in world["mark_lines"]["matches"][alias] if entry["scene_dir"] == "qy_zhongyuan")
            check(sample["source"] == describe_member(member) and sample["line_index"] == index
                  and sample["point_count"] == len(expected_points) and sample["first_point"] == actual["points"][0]
                  and sample["last_point"] == actual["points"][-1], f"archive line index {alias}")
    return {"links": len(link_rows), "paths": len(path_rows), "directed_pairs": len(directed_pairs),
            "inspected_mark_files": inspected, "matched_aliases": len(world["mark_lines"]["matches"]),
            "link_endpoint_disagreements": endpoint_disagreements, "resident_lines": list(WITNESSES)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--reports", type=Path, nargs=3, metavar=("WORLD", "TRADE", "RESIDENT"))
    args = parser.parse_args()
    if args.reports:
        result = compare_reports(args.archive, *(json.loads(path.read_bytes()) for path in args.reports))
    else:
        result = verify_resident(args.archive)
    print(json.dumps(result, indent=2))
