import argparse
import json
from pathlib import Path


REFERENCE = (
    Path(__file__).resolve().parents[2]
    / "server-resource-catalog" / "dar-startup-audit" / "reference.json"
)
COUNT_FIELDS = {
    "pointed_meshes": "sitelist_meshes",
    "directed_records": "directed_rows",
    "duplicate_records": "duplicate_extra_rows",
    "nonreciprocal_records": "without_reverse_rows",
    "triangle_endpoints": "triangle_distinct_ids_in_scene",
    "rectangle_endpoints": "rect_distinct_ids_in_scene",
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def require_equal(label, actual, expected):
    if actual != expected:
        raise ValueError(f"{label}: expected {expected!r}, got {actual!r}")


def verify_counts(label, actual, reference):
    expected = {key: reference[source] for key, source in COUNT_FIELDS.items()}
    # The original archive has no unresolved rows. Row and endpoint counts
    # differ when endpoints are missing, so only compare the clean case.
    require_equal(f"{label} baseline unresolved rows", reference["rows_with_unresolved_endpoint"], 0)
    expected["unresolved_endpoints"] = 0
    require_equal(label, {key: actual[key] for key in expected}, expected)


def verify_line(role, report, baseline):
    summary = baseline["summary"][role]
    require_equal(role, report["scope"], "offline_configured_relation_audit")
    require_equal(role, report["configuration"], summary["entry"].split("/payload/", 1)[1])
    require_equal(role, report["host_type"]["value"], summary["host_type"])
    require_equal(role, report["scene_count"], summary["scenes"])
    expected_scenes = [scene for scene in baseline["scenes"] if scene["role"] == role]
    actual_scenes = report["scenes"]
    require_equal(role, [(s["scene_id"], s["directory"]) for s in actual_scenes],
                  [(s["scene_id"], s["directory"]) for s in expected_scenes])
    verify_counts(role, report["totals"], summary["counts"])

    rectangle_records = 0
    for actual, expected in zip(actual_scenes, expected_scenes, strict=True):
        label = f"{role} scene {actual['scene_id']}"
        require_equal(label, actual["state"], "loaded")
        require_equal(label, actual["unavailable_members"], [])
        verify_counts(label, actual, expected["counts"])
        paths = actual["rectangle_paths"]
        # Each original DRT has a 3-byte tag and fixed 16-byte records.
        record_count, remainder = divmod(expected["members"]["area/recttree.drt"]["bytes"] - 3, 16)
        require_equal(label, remainder, 0)
        require_equal(label, (paths["records"], paths["geometry_path_matches"]),
                      (record_count, record_count))
        require_equal(label, paths["lookup_statuses"], {"resolved": record_count})
        require_equal(label, paths["issues"], [])
        rectangle_records += record_count
    return {"scenes": len(actual_scenes), **report["totals"],
            "rectangle_records_checked": rectangle_records}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare both relation audits with the independent archive reference")
    parser.add_argument("world_report")
    parser.add_argument("trade_report")
    args = parser.parse_args()
    baseline = read_json(REFERENCE)
    result = {
        role: verify_line(role, read_json(report), baseline)
        for role, report in (("world", args.world_report), ("trade", args.trade_report))
    }
    print(json.dumps(result, indent=2))
