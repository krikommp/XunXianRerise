"""Verify a bulk JSONL export against the independent archive table witnesses."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import PAYLOAD
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "table-export-reference/reference.json"


def digest(records):
    output = hashlib.sha256()
    for row in records:
        output.update((json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii"))
    return output.hexdigest()


def canonical(record):
    return [record[key] for key in ("member_order", "member", "source_ordinal", "line_start", "line_end", "cells")]


def compare_table(document, records, wanted):
    actual = document["raw_registration"]
    indexed = wanted["registration"]
    check((actual["source_ordinal"], actual["line_start"], actual["line_end"], actual["cells"],
           actual["declared_type_tokens"]) ==
          (indexed["source_record_ordinal"], indexed["physical_line_start"], indexed["physical_line_end"],
           indexed["raw_cells"], indexed["declared_type_tokens"]), "raw index registration")
    check(document["status"] == wanted["status"] and document["records"] == wanted["data_records"]
          and document["unique_integer_keys"] == wanted["unique_integer_keys"], "table status and key coverage")
    for member, expected in zip(document["requested_members"], wanted["members"], strict=True):
        check(all(member[key] == expected[key] for key in ("path", "member_order", "status", "sha256")), "member identity")
        if member["status"] == "present":
            check(all(member[key] == expected[key] for key in ("size_bytes", "source", "root_block", "encoding"))
                  and member["location"] == expected["origin"], "member provenance")
    check(len(records) == document["source_records"], "source records")
    rows = [row for row in records if row["record"] == "row"]
    check(digest(map(canonical, records)) == wanted["canonical_all_records_sha256"] and
          digest(map(canonical, rows)) == wanted["canonical_data_records_sha256"], "source JSONL digests")
    duplicate = defaultdict(list)
    for row in rows:
        if row["key_status"] == "duplicate":
            duplicate[str(row["key"])].append(canonical(row)[:-1])
    check(dict(duplicate) == wanted["ambiguous_keys"], "duplicate keys and locators")
    for witness in wanted["witnesses"]:
        record, = [row for row in rows if canonical(row)[:-1] == witness["locator"]]
        check(record["key"] == witness["key"] and digest([canonical(record)]) == witness["canonical_row_sha256"],
              "row witness location or key")
    return {"records": len(rows), "source_records": len(records), "duplicate_groups": len(duplicate),
            "status": document["status"]}


def verify(path, service):
    reference = json.loads(REFERENCE.read_bytes())
    selected = reference["tables"]
    metadata, summary, table_documents, target_rows = {}, {}, {}, defaultdict(list)
    counts = defaultdict(Counter)
    statuses = defaultdict(Counter)
    member_requests, present_members = defaultdict(set), defaultdict(set)
    archive_digest = hashlib.sha256()
    with path.open("rb") as stream:
        first = stream.readline()
        archive_digest.update(first)
        export = json.loads(first)
        check(export["record"] == "export" and export["schema_version"] == 1
              and export["archive_sha256"] == reference["archive_sha256"]
              and PAYLOAD + export["configuration"]["entry"] == reference["configs"][service]["entry"], "export provenance")
        for line in stream:
            archive_digest.update(line)
            document = json.loads(line)
            ns, kind = document["namespace"], document["record"]
            key = f"{ns}:{document.get('table_id')}"
            if kind == "namespace":
                check(ns not in metadata and ns not in summary, f"duplicate namespace: {ns}")
                metadata[ns] = document
            elif kind == "table":
                statuses[ns][document["status"]] += 1
                for member in document.get("requested_members", ()):
                    member_requests[ns].add(member["path"])
                    if member["status"] == "present":
                        present_members[ns].add(member["path"])
                if key in selected:
                    check(key not in table_documents, f"duplicate table: {key}")
                    table_documents[key] = document
            elif kind == "namespace_end":
                check(ns not in summary, f"duplicate namespace end: {ns}")
                summary[ns] = document
            else:
                counts[ns][kind] += 1
                if key in selected:
                    target_rows[key].append(document)
    check(metadata.keys() == summary.keys() == reference["startup_counts_reused"].keys(), "export namespace coverage")
    tables = {}
    for key, wanted in selected.items():
        index = metadata[wanted["namespace"]]["source"]
        check(all(index[field] == wanted["index"][field] for field in ("sha256", "root_block", "encoding", "size_bytes")),
              "index provenance")
        tables[key] = compare_table(table_documents[key], target_rows[key], wanted)
    for ns, expected in reference["startup_counts_reused"].items():
        states = statuses[ns]
        selected_count = sum(states.values()) - states["filtered_side"]
        check(metadata[ns]["registrations"] == sum(states.values()) == expected["all_index_registrations"]
              and selected_count == expected["selected_table_objects"]
              and states["loaded"] + states["empty"] + states["partial"] == expected["available_tables"]
              and len(member_requests[ns]) == expected["requested_members"]
              and len(present_members[ns]) == expected["available_member_requests"], f"{ns}: coverage")
        check(not (states["load_error"] or states["unregistered"] or counts[ns]["unpublished"])
              and set(counts[ns]) <= {"row", "prefix", "blank"}, f"{ns}: parsed stream")
        check(summary[ns]["table_statuses"] == states, f"{ns}: table totals")
        for kind, field in (("row", "data_records"), ("prefix", "prefix_records"), ("blank", "blank_records")):
            check(summary[ns][field] == counts[ns][kind], f"{ns}: {field}")
    return {"scope": "offline_table_export_acceptance", "export_sha256": archive_digest.hexdigest(),
            "namespaces": summary, "verified_tables": tables}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--service", choices=("world", "trade"), default="world")
    args = parser.parse_args()
    print(json.dumps(verify(args.export, args.service), ensure_ascii=False, indent=2))
