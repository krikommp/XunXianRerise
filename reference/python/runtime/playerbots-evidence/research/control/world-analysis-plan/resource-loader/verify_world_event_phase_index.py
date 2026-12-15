"""Verify all three type-3 callback inputs against the archived table and source index."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_resource_app import CATALOG, check
from verify_world_event_end_index import verify as verify_end


REFERENCE = CATALOG.parent / "world-event-reference/begin-step-slots"


def verify(report):
    frozen = json.loads((REFERENCE / "reference.json").read_bytes())
    rows = [json.loads(line) for line in (REFERENCE / "ordered-type-3-periods.jsonl").read_bytes().splitlines()]
    slots = frozen["table_149"]["slots"]
    check(report["scope"] == "static_world_event_phase_index", "phase index scope")
    check(report["slots"] == {
        name: {"id": slot["slot"], "column": slot["column"], "declaration": slot["header_raw"]}
        for name, slot in slots.items()
    }, "phase slots and original declarations")
    indexed = report["registrations"]
    verify_end({**report, "slot": report["slots"]["end"], "registrations": {
        key: {**entry, "connection": entry["connections"]["end"]} for key, entry in indexed.items()
    }})

    projection = []
    for event in report["events"]:
        interval = event["step_interval"]
        key = event["registration_id"]
        flags = [None] * len(slots)
        if key is not None:
            connections = indexed[str(key)]["connections"]
            flags = [connections[name]["selected"]["flag_raw"] for name in slots]
        projection.append([event["line"], event["event_id"], event["enabled_raw"], key, interval["raw"],
                           interval["minutes"], interval["kind"], *flags])
        check(interval["column"] == frozen["table_3"]["interval_column"]
              and interval["interval_seconds"] == (interval["minutes"] * 60 if interval["kind"] == "positive" else None),
              f"event {event['event_id']}: interval units")
    check(projection == rows, "physical row intervals and callback flags")

    for key, entry in frozen["registrations_by_id"].items():
        for phase, expected in entry["phases"].items():
            connection = indexed[key]["connections"][phase]
            selected = connection["selected"]
            check((selected["line"], selected["flag_raw"], selected["available"], selected["engine_id"]) ==
                  (entry["registration_line"], expected["registration_flag_raw"], None, None),
                  f"registration {key}, phase {phase}: registration inputs")
            source, = connection["source_candidates"]
            check((source["script_path"], source["resource"]["sha256"]) ==
                  (entry["source_path"], entry["source_sha256"]), f"registration {key}, phase {phase}: source")
            actual = [item["line"] for item in source["symbols"]
                      if item["definition"] and item["signature_matches"] and item["path"] == source["script_path"]]
            result_type = slots[phase]["header_raw"].split()[0]
            expected_lines = [item["physical_line"] for item in expected["direct_definitions"]
                              if item["return_type"] == result_type and item["parameter_types"] == ["int"]]
            check(actual == expected_lines, f"registration {key}, phase {phase}: exact definitions")

    return {"events": len(projection), "registrations": len(indexed),
            "intervals": dict(Counter(row[6] for row in projection)),
            "callback_flags": {
                name: dict(Counter(row[column] or "no_reference" for row in projection))
                for column, name in enumerate(slots, 7)
            }}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world_report", type=Path)
    parser.add_argument("trade_report", type=Path)
    args = parser.parse_args()
    world, trade = (json.loads(path.read_bytes()) for path in (args.world_report, args.trade_report))
    check(world.pop("configuration").endswith("/gzs_cfg1.txt") and
          trade.pop("configuration").endswith("/gzs_cfg9.txt") and world == trade,
          "two configured lines must share the original index")
    print(json.dumps(verify(world), indent=2))
