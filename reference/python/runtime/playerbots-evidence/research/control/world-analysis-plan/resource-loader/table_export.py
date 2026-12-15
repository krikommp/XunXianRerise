"""Stream UTF-8 table metadata and original cells without retaining the entire dump."""

from collections import Counter
from read_table import table_encoding
from table_loader import Catalog, MEMBER_ERRORS, row_key
from world_data import TableSet


def export_tables(resources, namespace, table_ids=()):
    encodings = {}

    def read(path):
        member = resources.read(namespace, path)
        encodings[path] = table_encoding(member.data, "gb18030")
        return member

    try:
        catalog = Catalog.read(read)
    except MEMBER_ERRORS as exc:
        yield {"record": "namespace_error", "namespace": namespace, "detail": str(exc)}
        return
    selected = tuple(dict.fromkeys(table_ids)) or tuple(catalog.registrations)
    yield {"record": "namespace", "namespace": namespace, "source": {**catalog.index, "encoding": encodings["index_list.txt"]},
           "registrations": len(catalog.registrations), "selected_tables": len(selected)}
    statuses = Counter()
    counts = Counter()
    for table_id in selected:
        registration = catalog.registrations.get(table_id)
        source_records = []
        loaded = TableSet.load_from_catalog(catalog, read, (table_id,), source_records=source_records)
        info = loaded.table_info(table_id)
        info.pop("index")
        identity = {"namespace": namespace, "table_id": table_id}
        statuses[info["status"]] += 1
        raw = None
        if registration is not None:
            raw = {"source_ordinal": registration.source_ordinal, "line_start": registration.line_start,
                   "line_end": registration.line, "cells": registration.cells,
                   "declared_type_tokens": registration.type_tokens}
        table = loaded.manager.tables.get(table_id)
        if table is not None:
            present = {member["path"]: member for member in info["members"]}
            info["requested_members"] = [
                {"member_order": member_order, "path": path, "status": "present", "encoding": encodings[path],
                 **present[path]} if path in present else
                {"member_order": member_order, "path": path, "status": "missing",
                 "size_bytes": None, "sha256": None, "encoding": None}
                for member_order, path in enumerate(table.registration.paths)
            ]
            info["unique_integer_keys"] = len(table.by_key) - len(table.ambiguous)
        yield {"record": "table", **identity, **info, "raw_registration": raw,
               "source_records": len(source_records), "duplicate_keys": sorted(table.ambiguous) if table is not None else []}
        ordinal = 0
        for kind, member_order, path, record, start, end, cells in source_records:
            extra = {}
            if kind == "row" and table is not None:
                column = table.registration.key_column
                raw_key = cells[column] if 0 <= column < len(cells) else None
                key = row_key(table.records[ordinal], column) if column >= 0 else None
                if column == -1:
                    state = "ordinal"
                elif key is not None:
                    state = "duplicate" if key in table.ambiguous else "unique"
                elif raw_key is None:
                    state = "missing_cell"
                else:
                    state = "blank" if not raw_key.strip() else "invalid"
                extra = {"ordinal": ordinal, "key": key, "key_raw": raw_key, "key_status": state}
                ordinal += 1
            elif kind == "row":
                kind = "unpublished"
            counts[kind] += 1
            yield {"record": kind, **identity, "member": path, "member_order": member_order,
                   "source_ordinal": record, "line_start": start, "line_end": end, "cells": cells, **extra}
    yield {"record": "namespace_end", "namespace": namespace, "table_statuses": dict(statuses),
           "prefix_records": counts["prefix"], "blank_records": counts["blank"],
           "unpublished_records": counts["unpublished"], "data_records": counts["row"]}
