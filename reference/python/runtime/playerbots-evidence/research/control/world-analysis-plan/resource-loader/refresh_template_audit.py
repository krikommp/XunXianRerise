"""Audit the ordered refresh and definition joins from the normal resource readers."""

import csv
import hashlib
import json
from collections import Counter, defaultdict

from area_query import (
    REFRESH_DETAILS, REFRESH_FORMATS, REFRESH_TEMPLATES, REFRESH_TEMPLATE_TABLES,
    add_refresh_templates,
)
from read_table import parse_int
from table_loader import describe
from world_data import TableSet, named_refresh_paths, read_named_refresh


def json_line(value):
    return (json.dumps(value, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _source(source):
    return {"origin": "package" if source["source"] == "pack" else "loose",
            "root_block": source["root_block"],
            "size_bytes": source["size_bytes"], "sha256": source["sha256"]}


def _duplicates(table):
    lines = defaultdict(list)
    column = table.registration.key_column
    if column >= 0 and table.ambiguous:
        for row in table.records:
            if column >= len(row.cells):
                continue
            try:
                key = parse_int(row.cells[column])
            except ValueError:
                continue
            if key in table.ambiguous:
                lines[key].append(row.line)
    return lines


def _lines(reference, duplicates):
    if reference["status"] == "found":
        return [reference["definition"]["line"]]
    return duplicates.get(reference["id"], [])


def _candidate(reference, detail_name, primary_duplicates, detail_duplicates):
    primary_status = {"empty_reference": "empty_token", "invalid_reference": "invalid_token",
                      "row_missing": "primary_missing", "row_ambiguous": "primary_ambiguous",
                      "found": "primary_found"}
    status = reference["status"]
    result = {"raw": reference["raw"], "key": reference["id"], "primary_lines": _lines(reference, primary_duplicates),
              "status": primary_status.get(status, status)}
    if status == "found":
        detail = reference[detail_name]
        detail_status = {"column_missing": "short", "empty_reference": "empty", "invalid_reference": "invalid",
                         "row_missing": "missing", "row_ambiguous": "ambiguous"}
        result["detail"] = {"raw": detail["raw"], "key": detail["id"], "lines": _lines(detail, detail_duplicates),
                            "status": detail_status.get(detail["status"], detail["status"])}
    return result


def _audit_kind(resources, main, kind, paths, duplicates):
    primary_id, columns = REFRESH_TEMPLATES[kind]
    detail_name, detail_field, detail_id, _ = REFRESH_DETAILS[kind]
    prefix = REFRESH_FORMATS[kind][0] + "/"
    counts, witnesses, manifests = Counter(), defaultdict(list), []
    all_rows, all_candidates = hashlib.sha256(), hashlib.sha256()
    for path in paths:
        if not path.startswith(prefix):
            continue
        counts["directory_members"] += 1
        try:
            member, _, named = read_named_refresh(resources, path)
        except (ValueError, OSError, csv.Error) as exc:
            counts["read_error"] += 1
            manifests.append({"path": path, "status": "read_error", "error": str(exc)})
            continue
        manifest = {"path": path, **_source(describe(member, path))}
        if named is None:
            status = "not_refresh_table" if member.data else "empty_file"
            counts[status] += 1
            manifests.append({**manifest, "status": status, "keyed_rows": 0})
            continue
        records = sorted((row.first_line, key, row) for key, rows in named.by_id.items() for row in rows)
        joined = add_refresh_templates({"refresh_kind": kind,
                                       "records": [{"raw_fields": row.cells} for _, _, row in records]}, main)
        counts["refresh_files"] += 1
        counts["keyed_rows"] += len(records)
        counts["unkeyed_rows"] += len(named.unkeyed_lines)
        for key, key_rows in named.by_id.items():
            if len(key_rows) > 1:
                witnesses["duplicate_refresh_keys"].append({
                    "path": path, "refresh_key": key, "physical_lines": [row.first_line for row in key_rows],
                })
        row_digest, candidate_digest = hashlib.sha256(), hashlib.sha256()
        for (first, key, row), linked in zip(records, joined["records"], strict=True):
            templates = linked["templates"]
            raw = templates["raw"]
            observation = [first, row.last_line, key, raw]
            row_digest.update(json_line(observation))
            all_rows.update(json_line([path, *observation]))
            counts["empty_template_column"] += raw == ""
            counts["short_template_column"] += raw is None
            for ordinal, linked_candidate in enumerate(templates["candidates"]):
                candidate = _candidate(linked_candidate, detail_name, duplicates[primary_id], duplicates[detail_id])
                observation = [first, key, ordinal, candidate]
                candidate_digest.update(json_line(observation))
                all_candidates.update(json_line([path, *observation]))
                counts["integer_occurrences"] += candidate["key"] is not None
                exception = {"path": path, "physical_line": first, "refresh_key": key,
                             "template_raw": raw, "ordinal": ordinal, **candidate}
                counts[candidate["status"]] += 1
                if candidate["status"] != "primary_found":
                    witnesses["candidate_exceptions"].append(exception)
                else:
                    detail_status = candidate["detail"]["status"]
                    counts[f"detail_{detail_status}"] += 1
                    if detail_status != "found":
                        witnesses["detail_exceptions"].append(exception)
        manifests.append({**manifest, "status": "refresh", "keyed_rows": len(records),
                          "keyed_order_sha256": row_digest.hexdigest(),
                          "candidate_order_sha256": candidate_digest.hexdigest()})
    return {"prefix": prefix, "primary_table": primary_id, "detail_table": detail_id,
            "detail_column": columns[detail_field], "counts": dict(counts), "files": manifests,
            "keyed_order_sha256": all_rows.hexdigest(), "candidate_order_sha256": all_candidates.hexdigest(),
            "witnesses": dict(witnesses)}


def audit_refresh_templates(resources):
    main = TableSet.load(resources, "mb", REFRESH_TEMPLATE_TABLES)
    paths = tuple(named_refresh_paths(resources))
    definitions, duplicates = {}, {}
    for table_id in sorted(REFRESH_TEMPLATE_TABLES):
        info = main.table_info(table_id)
        table = main.manager.tables.get(table_id)
        duplicates[table_id] = _duplicates(table) if table else {}
        definitions[str(table_id)] = {
            "status": info["status"], "index_line": info.get("registration", {}).get("index_line"),
            "key_column": info.get("registration", {}).get("key_column"),
            "members": [_source(member) | {"path": member["path"]}
                        for member in info.get("members", ())],
            "missing_members": info.get("missing_members", ()),
            "distinct_keys": len(table.by_key) if table else 0,
            "duplicate_keys": [[key, lines] for key, lines in duplicates[table_id].items()],
        }
    kinds = {kind: _audit_kind(resources, main, kind, paths, duplicates) for kind in REFRESH_FORMATS}
    status = "loaded" if all(table["status"] == "loaded" and table["key_column"] == 1
                             for table in definitions.values()) and all(
        not group["counts"].get("read_error") for group in kinds.values()) else "incomplete"
    index = _source(main.manager.index) if main.manager.index else None
    return {"status": status, "main_index": index, "definition_tables": definitions, "kinds": kinds}
