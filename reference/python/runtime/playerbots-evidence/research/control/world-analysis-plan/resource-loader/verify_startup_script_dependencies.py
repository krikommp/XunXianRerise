"""Compare configured source closure reports with a detached resident session."""

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_resident import run_case
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, build_release, check
from verify_scene71_preload_refresh import REFERENCE as SCENE_REFERENCE


DEPENDENCY_REFERENCE = CATALOG.parent / "startup-script-include-closure/reference.json"
EDGE_STATES = {"resolved": "resolved", "missing": "missing_member",
               "unresolved_operand": "nonliteral_operand", "outside_script_root": "unsupported_path"}


def verify_archive(world, trade):
    reference = json.loads(DEPENDENCY_REFERENCE.read_bytes())
    summaries = {}
    for role, report in (("world", world), ("trade", trade)):
        index = report["script_dependencies"]
        role_reference = reference["roles"][role]
        check(index["state"] == "collected", f"{role}: dependency index unavailable")
        actual = [request for request in index["requests"] if request.get("selected_registration")
                  and request["selected_registration"]["flag_value"] == 1]
        for request, expected in zip(actual, role_reference["invocations"], strict=True):
            registration = request["selected_registration"]
            first = expected["registration_rows"][0]
            check((request["scene_id"], request["slot"], request["connection_key"], registration["line"],
                   registration["row_key"], registration["flag_raw"], request["root_paths"]) ==
                  (expected.get("scene_id"), expected["slot"], expected["module"], first["line"],
                   first["row_key"], first["flag_raw"], expected["source_roots"]),
                  f"{role}: callback root selection for {request['connection_key']}")
        check(list(index["roots"]) == list(dict.fromkeys(path for request in actual for path in request["root_paths"])),
              f"{role}: root ordering")
        check(len(index["roots"]) == role_reference["root_count"] and
              len(index["files"]) == role_reference["member_count"], f"{role}: closure size")
        for root, closure in index["roots"].items():
            expected = reference["per_root_closure"][root]
            check(closure["files_in_first_visit_order"] == expected["members_in_first_visit_order"] and
                  [{"source": edge["source"], "line": edge["line"], "target": edge["candidate"]}
                   for edge in closure["cycle_edges"]] == expected["back_edges"], f"{role}: traversal for {root}")
        for path, member in index["files"].items():
            expected = reference["members"][path]
            check(member["encoding"] == expected["encoding"] and
                  all(member["source"][key] == expected[key] for key in ("root_block", "size_bytes", "sha256")),
                  f"{role}: original bytes and encoding of {path}")
            actual_edges = [(edge["line"], edge["operand"], edge["candidate"], EDGE_STATES[edge["status"]],
                             edge["other_same_basename_members"], edge["other_casefold_path_members"])
                            for edge in member["includes"]]
            expected_edges = [(edge["source_line_1based"], edge["raw_operand"], edge["candidate"], edge["status"],
                               edge["other_same_basename_members"], edge["other_casefold_path_members"])
                              for edge in expected["includes"]]
            check(actual_edges == expected_edges, f"{role}: include occurrences in {path}")
        summaries[role] = {"requests": len(index["requests"]), "enabled_requests": len(actual),
                           "roots": len(index["roots"]), "files": len(index["files"]),
                           "include_statuses": index["include_statuses"]}
    return summaries


def verify_resident(source, standalone):
    routes = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]
    selected = routes["trade"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    witness = json.loads(SCENE_REFERENCE.read_bytes())["witness"]
    instance = json.loads((CATALOG.parent / "scene71-instance-input/reference.json").read_bytes())

    def compare(request):
        def index(**fields):
            reply = request("startup-script-dependencies", **fields)
            check(reply["ok"], f"dependency request failed: {reply}")
            return reply["result"]

        resident = index()
        check(resident == standalone, "detached dependency graph differs from full archive")
        scene71 = index(scene_id=71)
        check(scene71["requests"] == [r for r in resident["requests"] if r["scene_id"] == 71],
              "scene filter changed startup request records")
        check(scene71["roots"].keys() <= resident["roots"].keys()
              and all(scene71["files"][path] == resident["files"][path] for path in scene71["files"]),
              "scene filter changed dependency provenance")
        check(index(scene_id=2**31 - 1)["requests"] == [], "unknown scene matched a startup request")
        return {"requests": len(resident["requests"]), "roots": len(resident["roots"]),
                "files": len(resident["files"]), "scene71_roots": list(scene71["roots"])}

    with TemporaryDirectory(prefix="resident-script-dependencies-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "repeat.pyz")
        result = run_case(release, archive, "trade", selected, witness, instance, after_detach=compare)
    return {"input_members": count, "package": package, "detached": result["detached_queries"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("trade_report", type=Path)
    parser.add_argument("--world-report", type=Path, help="compare both standalone reports with the frozen archive baseline")
    args = parser.parse_args()
    trade = json.loads(args.trade_report.read_bytes())
    if args.world_report:
        result = verify_archive(json.loads(args.world_report.read_bytes()), trade)
    else:
        result = verify_resident(args.archive, trade["script_dependencies"])
    print(json.dumps(result, indent=2))
