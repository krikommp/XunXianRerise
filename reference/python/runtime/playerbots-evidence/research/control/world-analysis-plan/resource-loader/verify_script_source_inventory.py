"""Compare every effective script and include occurrence with the frozen archive inventory."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from text_resources import LITERAL
from script_include_plan import script_include_plan
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "script-corpus-reference"
ORIGINS = {"disk": "loose", "pack": "package"}
EDGE_STATES = {"resolved": "resolved", "missing": "missing_member",
               "unresolved_operand": "nonliteral_operand", "outside_script_root": "unsupported_path"}


def edge_projection(edge):
    literal = LITERAL.fullmatch(edge["operand"])
    return [edge["line"], edge["operand"], (literal[1] or literal[2]) if literal else None,
            ("quote" if literal[1] else "angle") if literal else None,
            edge["candidate"], EDGE_STATES[edge["status"]],
            edge["other_same_basename_members"], edge["other_casefold_path_members"]]


def verify_conditions(files, witnesses):
    repeat = witnesses["repeat_with_header_guard"]
    conditional = witnesses["conditional_branch"]
    cases = [
        ("inc/globaldef.h", repeat["globaldef_guard"]),
        ("inc/globalfunc.h", repeat["globalfunc_guard"]),
        (conditional["header"], conditional["header_guard"]),
    ]
    for path, expected in cases:
        opening, definition, closing = map(int, expected["source_directives"])
        check(files[path]["include_guard"] == {"macro": expected["macro"], "opening_line": opening,
                                               "definition_line": definition, "closing_line": closing},
              f"{path}: structured original guard")
    header = files[conditional["header"]]
    guarded_lines = {edge["source_line_1based"] for edge in conditional["header_include_edges"]}
    check(all(edge["conditions"][0]["opening"]["operand"] == conditional["header_guard"]["macro"]
              for edge in header["includes"] if edge["line"] in guarded_lines), "conditional include context")
    direct = witnesses["direct_repeat_lexical_only"]
    check([edge["line"] for edge in files[direct["root"]]["includes"] if edge["candidate"] == direct["header"]]
          == [edge["source_line_1based"] for edge in direct["include_edges"]], "repeated includes were collapsed")
    inline = files[direct["header"]]["preprocessor_directives"][-1]
    check(inline["line"] == direct["header_last_physical_line"] and inline["directive"] == "endif"
          and inline["inline_raw"] == "#endif", "inline closing token representation")


def verify_open_order(inventory):
    globaldef = ("inc/globaldef.h", True)
    senddef = ("inc/senddef.h", True)
    expected = [
        ("common_script/i_itemstate.c", (),
         [globaldef, senddef, ("inc/globalfunc.h", True), ("inc/globaldef.h", False), ("inc/senddef.h", False)]),
        ("common_script/i_itemstate.c", ("__GlobalFunc_H__",),
         [globaldef, senddef, ("inc/globalfunc.h", False)]),
        ("dungeon_script/hedixiagu/c_hdxg.c", (), [senddef, ("inc/senddef.h", False)]),
        ("dungeon_script/hedixiagu/c_hdxg.c", ("__DefSendJM_H__",),
         [("inc/senddef.h", False), ("inc/senddef.h", False)]),
    ]
    for entry, initial, opened in expected:
        projected = script_include_plan(inventory, entry, initial)
        actual = [(record["path"], record["guard_body_expected"]) for record in projected["opens"]]
        if entry.startswith("dungeon_script/"):
            actual = [record for record in actual if record[0] == senddef[0]]
        check(projected["state"] == "projected" and actual == opened,
              f"{entry} with {initial}: projected include order or protected body differs: {projected['failure']}")
    return len(expected)


def verify(world, trade):
    check(world.pop("configuration").endswith("/gzs_cfg1.txt") and
          trade.pop("configuration").endswith("/gzs_cfg9.txt") and world == trade,
          "two configured lines differ")
    check(not world["source_errors"], "an effective source failed to load")
    expected = json.loads((REFERENCE / "reference.json").read_bytes())
    rows = (REFERENCE / "effective-script-graph.jsonl").read_bytes()
    check(hashlib.sha256(rows).hexdigest() == expected["effective_sources"]["stream"]["sha256"],
          "frozen source stream integrity")
    files = world["files"]
    for (path, actual), encoded in zip(files.items(), rows.splitlines(), strict=True):
        member = actual["source"]
        projection = [path, ORIGINS[member["source"]], member["root_block"], member["size_bytes"],
                      member["sha256"], actual["encoding"], [edge_projection(edge) for edge in actual["includes"]]]
        check(projection == json.loads(encoded), f"{path}: effective source or include occurrences differ")
    totals = expected["effective_sources"]
    diagnostics = expected["path_diagnostics"]
    check(world["source_count"] == totals["totals"]["source_units"] and
          world["directory_counts"] == {key: row["source_units"] for key, row in totals["by_top_level_directory"].items()},
          "source counts by directory")
    check(world["include_statuses"] == {key: n for key, n in diagnostics["resolution_counts"].items()
                                         if n and key != "with_other_same_basename"} and
          world["duplicate_module_names"] == diagnostics["duplicate_c_module_keys"], "path diagnostics")
    expected_overrides = diagnostics["loose_overrides"]
    check(world["loose_overrides"].keys() == expected_overrides.keys(), "loose override coverage")
    for path, entry in world["loose_overrides"].items():
        original = expected_overrides[path]
        check(all(entry["effective"][key] == original["effective"][key] for key in ("sha256", "size_bytes"))
              and all(entry["packed"][key] == original["shadowed"][key]
                      for key in ("sha256", "size_bytes", "root_block")), f"{path}: effective and shadowed provenance")
    verify_conditions(files, expected["archived_preprocessing_witnesses"])
    return {"sources": world["source_count"], "includes": totals["totals"]["include_occurrences"],
            "include_conditions": world["include_condition_counts"], "loose_overrides": list(expected_overrides),
            "module_name_collisions": len(world["duplicate_module_names"]),
            "include_plan_witnesses": verify_open_order(world)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world_report", type=Path)
    parser.add_argument("trade_report", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.world_report.read_text(encoding="utf-8-sig")),
                            json.loads(args.trade_report.read_text(encoding="utf-8-sig"))),
                     indent=2))
