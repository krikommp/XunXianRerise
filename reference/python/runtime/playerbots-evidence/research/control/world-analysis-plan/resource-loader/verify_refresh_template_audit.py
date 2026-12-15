"""Compare both configured audit reports with the independently frozen archive reference."""

import argparse
import json
from pathlib import Path


REFERENCE = Path(__file__).resolve().parents[2] / "server-resource-catalog/refresh-template-coverage"
COUNT_FIELDS = (
    "directory_members", "refresh_files", "empty_file", "not_refresh_table", "keyed_rows",
    "unkeyed_rows", "short_template_column", "empty_template_column", "integer_occurrences",
    "primary_found", "primary_missing", "primary_ambiguous", "empty_token", "invalid_token",
    "detail_found", "detail_empty", "detail_ambiguous", "detail_missing", "detail_invalid", "detail_short",
)


def check(actual, expected, where):
    if actual != expected:
        raise ValueError(f"{where}: expected {expected!r}, got {actual!r}")


def verify(path, entry, reference, files):
    report = json.loads(path.read_text(encoding="utf-8"))
    check(report.pop("configuration"), f"runtime/xx/shm/TTYGZS/debugS/{entry}", path.name)
    check(report["world_root"], "runtime/xx/shm/TTYGZS", "configured world root")
    check(report["status"], "loaded", "audit status")
    check(report["main_index"], reference["main_index"], "main index provenance")
    check(report["definition_tables"].keys(), reference["definition_tables"].keys(), "definition table IDs")
    for table_id, expected in reference["definition_tables"].items():
        actual = report["definition_tables"][table_id]
        check(actual["status"], "loaded", f"table {table_id} status")
        check(actual["missing_members"], [], f"table {table_id} missing members")
        check(len(actual["members"]), 1, f"table {table_id} member count")
        projection = {**actual["members"][0], "index_line": actual["index_line"],
                      "key_column": actual["key_column"], "distinct_keys": actual["distinct_keys"],
                      "duplicate_keys": actual["duplicate_keys"]}
        check(projection, expected, f"table {table_id}")
    check(report["kinds"].keys(), reference["kinds"].keys(), "refresh kinds")
    for kind, expected in reference["kinds"].items():
        actual = report["kinds"][kind]
        for field in ("prefix", "primary_table", "detail_table", "detail_column",
                      "keyed_order_sha256", "candidate_order_sha256"):
            check(actual[field], expected[field], f"{kind} {field}")
        for field in COUNT_FIELDS:
            check(actual["counts"].get(field, 0), expected["counts"].get(field, 0), f"{kind} {field}")
        for group in ("duplicate_refresh_keys", "candidate_exceptions", "detail_exceptions"):
            check(actual["witnesses"].get(group, []), expected["witnesses"].get(group, []), f"{kind} {group}")
        expected_files = [item for item in files if item["path"].startswith(expected["prefix"])]
        check(len(actual["files"]), len(expected_files), f"{kind} file count")
        for got, wanted in zip(actual["files"], expected_files, strict=True):
            check(got, wanted, wanted["path"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world_report", type=Path)
    parser.add_argument("trade_report", type=Path)
    args = parser.parse_args()
    reference = json.loads((REFERENCE / "reference.json").read_text(encoding="ascii"))
    files = [json.loads(line) for line in (REFERENCE / "files.jsonl").read_text(encoding="ascii").splitlines()]
    world = verify(args.world_report, "gzs_cfg1.txt", reference, files)
    trade = verify(args.trade_report, "gzs_cfg9.txt", reference, files)
    check(world == trade, True, "world and trade report equality")
    print(f"Both lines match {len(files)} member manifests, all row and candidate digests, and exception witnesses.")


if __name__ == "__main__":
    main()
