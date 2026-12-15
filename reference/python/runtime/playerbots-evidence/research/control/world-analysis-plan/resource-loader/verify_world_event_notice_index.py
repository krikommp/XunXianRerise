"""Compare both notice projections with the raw archive and local client text."""

import argparse
from collections import Counter
import csv
import io
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resource_mount import WorldResources, describe_member
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "world-event-reference/phase-notices"
PHASES = ("begin", "step", "end")


def raw_rows(member):
    reader = csv.reader(io.StringIO(member.data.decode("gb18030"), newline=""), delimiter="\t", strict=True)
    return [(reader.line_num, row) for row in reader if row]


def verify(archive, client_root, world, trade):
    check(world.pop("configuration").endswith("/gzs_cfg1.txt") and
          trade.pop("configuration").endswith("/gzs_cfg9.txt") and world == trade, "configured lines diverged")
    check(world["status"] == "loaded" and world["client_text"]["status"] == "loaded", "notice table availability")
    expected = [json.loads(line) for line in (REFERENCE / "ordered-type-3-notices.jsonl").read_bytes().splitlines()]
    with WorldResources(archive, "dynamicmb") as resources:
        member = resources.read("dynamicmb", "world_event.txt")
    check(world["event_table"][0]["sha256"] == describe_member(member)["sha256"], "actual server source")
    source = {line: fields for line, fields in raw_rows(member) if len(fields) > 15 and fields[3] == "3"}
    projected, requests = [], Counter()
    client_keys = set()
    for row in world["events"]:
        original = source[row["line"]]
        scope = row["scope_field"]
        check(scope["raw"] == original[13] and scope["mode"] == (0 if original[13] == "0" else None)
              and row["script_parameters_raw"] == original[15], f"event {row['event_id']}: scope and script inputs")
        item = [row["line"], row["event_id"], row["enabled_raw"]]
        for phase in PHASES:
            notice = row["notices"][phase]
            item.extend((notice["raw"], [candidate["id"] for candidate in notice["candidates"]]))
            for ordinal, candidate in enumerate(notice["candidates"]):
                key = candidate["id"] & 0xffff
                check((candidate["ordinal"], candidate["client_text_key"]) == (ordinal, key),
                      f"event {row['event_id']}: notice order or key width")
                check(candidate["request_state"] == ("configured_scope" if scope["mode"] == 0 else "scope_unavailable"),
                      f"event {row['event_id']}: scope eligibility")
                client_keys.add(key)
                requests[candidate["request_state"]] += 1
        projected.append(item)
    check(projected == expected, "original type-3 event rows or candidate order differs")

    with WorldResources(client_root, "mb") as resources:
        index = resources.read("mb", "index_list.txt")
        id28, = (row for _, row in raw_rows(index) if len(row) > 3 and row[1] == "28")
        check(id28[2:4] == ["etc/text", "0"], "client table 28 registration")
        text = resources.read("mb", "etc/text.txt")
    report = world["client_text"]
    check(report["members"][0]["sha256"] == describe_member(text)["sha256"], "client text source")
    reference = {}
    for line, fields in raw_rows(text):
        token = fields[0]
        if token.isascii() and token.isdecimal() and (key := int(token)) in client_keys:
            check(key not in reference, f"client text key {key} is ambiguous")
            reference[key] = (line, fields)
    check(set(report["entries"]) == {str(key) for key in client_keys} == {str(key) for key in reference},
          "local client text coverage")
    for key, (line, fields) in reference.items():
        entry = report["entries"][str(key)]
        check((entry["state"], entry["line"], entry["text_raw"], entry["display_columns_raw"]) ==
              ("resolved", line, fields[1], {str(col): fields[col] if len(fields) > col else None for col in (2, 3)}),
              f"client text key {key}: raw body and display columns")
    return {"type_3_events": len(projected), "notice_occurrences": sum(requests.values()),
            "client_text_keys_resolved": len(reference), "requests_by_scope": dict(requests),
            "candidate_count_distribution": world["candidate_count_distribution"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("client_root", type=Path)
    parser.add_argument("world", type=Path)
    parser.add_argument("trade", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive, args.client_root, json.loads(args.world.read_bytes()),
                            json.loads(args.trade.read_bytes())), indent=2))
