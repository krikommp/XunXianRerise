"""Compare the end-slot resource index with independent raw archive witnesses."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "world-event-reference/end-slot-36"
ROW_FIELDS = ("line", "event_id", "enabled_raw", "type_raw", "parameters_raw", "first_token",
              "registration_id", "reference_status")
SLOT_STATES = {"enabled": "awaiting_module_and_declaration_result", "disabled": "disabled"}


def verify(report):
    reference = json.loads((REFERENCE / "reference.json").read_bytes())
    rows = [json.loads(line) for line in (REFERENCE / "ordered-type-3.jsonl").read_bytes().splitlines()]
    summary = reference["summary"]
    check(report["status"] == "loaded" and report["slot"] ==
          {"id": 36, "column": 39, "declaration": "void WorldEvent_End(int)"}, "end-slot declaration")
    check(report["total_event_records"] == summary["all_events"]
          and report["reference_statuses"] == summary["reference_status_counts"], "event counts")
    check([[row[field] for field in ROW_FIELDS] for row in report["events"]] == rows,
          "physical type-3 rows differ from original bytes")
    check(all(row["callback_arguments"] == ([row["event_id"]] if row["registration_id"] is not None else None)
              for row in report["events"]), "declared integer argument")
    check(report["tables"]["events"][0]["sha256"] == reference["dynamic_table_3"]["sha256"]
          and report["tables"]["registrations"][0]["sha256"] == reference["main_table_149"]["sha256"],
          "table provenance")

    keys = reference["registrations_by_first_item_id"]
    check(report["registrations"].keys() == keys.keys(), "registration ID coverage")
    for key, expected in keys.items():
        record = report["registrations"][key]
        check(record["state"] == "registration_hit", f"registration {key}: state")
        check([(item["line"], item["module"]) for item in record["numeric_rows"]] ==
              [(item["physical_line"], item["module"]) for item in expected["numeric_rows"]],
              f"registration {key}: numeric rows")
        check(record["selected_numeric_row"] == expected["numeric_rows"][-1]["physical_line"],
              f"registration {key}: selected numeric row")
        connection = record["connection"]
        selected = connection["selected"]
        first = expected["first_module_row"]
        check((selected["line"], selected["row_key"], selected["flag_raw"], selected["state"]) ==
              (first["physical_line"], first["id"], first["slot_36_flag_raw"], SLOT_STATES[expected["slot_status"]]),
              f"registration {key}: first module registration")
        check(selected["engine_id"] is None and selected["available"] is None,
              f"registration {key}: engine observations must be absent")
        actual_sources = connection["source_candidates"]
        expected_sources = expected["source_candidates"]
        check([item["script_path"] for item in actual_sources] == [item["path"] for item in expected_sources],
              f"registration {key}: source candidates")
        for actual, source in zip(actual_sources, expected_sources, strict=True):
            effective = source["versions_in_same_path_priority_order"][0]
            check(actual["resource"]["sha256"] == effective["sha256"], f"registration {key}: source SHA-256")
            exact = [item["line"] for item in actual["symbols"] if item["definition"] and item["signature_matches"]
                     and item["path"] == actual["script_path"]]
            expected_lines = [item["physical_line"] for item in effective["end_definitions"]
                              if item["return_type"] == "void" and item["parameter_types"] == ["int"]]
            check(exact == expected_lines, f"registration {key}: direct definition lines")

    slot_labels = {state: label for label, state in SLOT_STATES.items()}
    slot_counts = Counter(slot_labels[report["registrations"][str(row["registration_id"])]["connection"]["selected"]["state"]]
                          for row in report["events"] if row["registration_id"] is not None)
    check(slot_counts == summary["slot_status_event_counts"], "slot status by physical event row")
    return {"events": len(rows), "registration_ids": len(keys),
            "enabled_counts": dict(Counter(row["enabled_raw"] for row in report["events"])),
            "registration_statuses": report["reference_statuses"],
            "slot_status_event_counts": dict(slot_counts)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.report.read_bytes())), indent=2))
