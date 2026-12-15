"""Inspect the secondary reads of a resident named interlocution registration."""

import re
from collections import Counter
from datetime import datetime

from resource_mount import describe_member, resource_path
from text_resources import load_tsv

LUNAR_PATH = "mb/server/script_excel/interlocution/lunar_calendar_map.txt"
_COLUMNS = {"dynamic_pool": 11, "teaching_pool": 5, "rookie_quest": 10,
            "holiday_index": 3, "holiday_leaf": 11, "lunar_map": 4, "holiday_info": 5}
_KEYED = {"dynamic_pool", "teaching_pool", "rookie_quest", "holiday_leaf", "lunar_map"}
_INTEGER = re.compile(r"[+-]?[0-9]{1,10}")
_SOLAR = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})(?: +([0-9]{1,2}):([0-9]{1,2})(?::([0-9]{1,2}))?)?")


def _integer(text):
    text = text.strip()
    if not _INTEGER.fullmatch(text):
        return None
    value = int(text)
    return value if -(2**31) <= value < 2**31 else None


def _mb_path(path):
    if path:
        try:
            normalized = resource_path(path)
        except ValueError:
            return None
        if normalized.startswith("mb/"):
            return normalized
    return None


def _summarize_records(records, role, calendar_year):
    expected = _COLUMNS[role]
    widths = Counter(len(record.cells) for record in records)
    nonempty_widths = Counter(len(record.cells) for record in records if any(record.cells))
    result = {"logical_records": len(records), "width_counts": dict(sorted(widths.items())),
              "nonempty_width_counts": dict(sorted(nonempty_widths.items())),
              "blank_records": len(records) - sum(nonempty_widths.values()),
              "expected_width": expected, "records_with_other_width": len(records) - widths[expected]}
    if role in _KEYED:
        keys = [_integer(record.cells[0]) if record.cells else None for record in records]
        valid = [key for key in keys if key is not None]
        result.update(integer_key_records=len(valid), distinct_integer_keys=len(set(valid)))
    if role == "lunar_map":
        years = Counter(_integer(record.cells[2]) for record in records if len(record.cells) == expected)
        years.pop(None, None)
        result["year_counts"] = dict(sorted(years.items()))
        if calendar_year is not None:
            result["records_in_year_window"] = sum(count for year, count in years.items()
                                                   if calendar_year <= year <= calendar_year + 2)
    return result


def _inspect(resources, path, role, calendar_year):
    canonical = _mb_path(path)
    metadata = {"role": role, "path": canonical}
    if canonical is None:
        return {**metadata, "status": "invalid_path" if path else "path_not_configured"}, ()
    try:
        member = resources.read("mb", canonical[3:])
    except FileNotFoundError:
        return {**metadata, "status": "missing"}, ()
    except (OSError, ValueError):
        return {**metadata, "status": "read_error"}, ()

    metadata["source"] = {**describe_member(member), "root_block": getattr(member, "root_block", None)}
    try:
        table = load_tsv(member.data, "gb18030")
    except ValueError:
        return {**metadata, "status": "invalid_tsv"}, ()
    records = table.records[1:]
    header_width = len(table.records[0].cells) if table.records else None
    return {**metadata, "status": "parsed", "header_width": header_width,
            **_summarize_records(records, role, calendar_year)}, records


def inspect_interlocution_member(resources, path, role, *, calendar_year=None):
    """Inspect a named member separately from the modeled startup read sequence."""
    if role not in _COLUMNS:
        raise ValueError("unknown interlocution member role")
    metadata, _ = _inspect(resources, path, role, calendar_year)
    return metadata


def _solar_valid(text, calendar_year):
    match = _SOLAR.fullmatch(text)
    if match is None:
        return False
    year, month, day, hour, minute, second = (int(part or 0) for part in match.groups())
    try:
        datetime(year, month, day, hour, minute, second)
        if calendar_year != year:
            datetime(calendar_year, month, day)
    except ValueError:
        return False
    return True


def _holiday_target(record, calendar_year, prior_lunar_ids):
    cells = record.cells
    path = _mb_path(cells[2]) if len(cells) >= 3 else None
    entry = {"index_line": record.first_line, "path": path, "selector": None}
    if len(cells) != _COLUMNS["holiday_index"]:
        return {**entry, "status": "invalid_index_width"}
    solar = cells[0].strip()
    lunar_raw = cells[1].strip()
    lunar = _integer(lunar_raw) if lunar_raw else 0
    if lunar is None or bool(solar) == bool(lunar):
        return {**entry, "status": "invalid_date_selector"}
    if solar:
        entry["selector"] = "solar"
        if not _solar_valid(solar, calendar_year):
            return {**entry, "status": "invalid_solar_date"}
    else:
        entry["selector"] = "lunar"
        if prior_lunar_ids is None:
            return {**entry, "status": "skipped_lunar_map_unavailable"}
        if lunar not in prior_lunar_ids:
            return {**entry, "status": "skipped_lunar_mapping_missing"}
    return {**entry, "status": "eligible" if path else "invalid_leaf_path"}


class _SecondaryRead:
    def __init__(self, resources, calendar_year, prior_lunar_ids):
        self.resources = resources
        self.calendar_year = calendar_year
        self.prior_lunar_ids = prior_lunar_ids
        self.read_order = []
        self.shared_task_pools = {}

    def read(self, row, path, role):
        result, records = _inspect(self.resources, path, role, self.calendar_year)
        if result["path"] is not None:
            self.read_order.append({"registration_line": row.line_1based,
                                    **{field: result[field] for field in ("path", "role", "status")}})
        return result, records

    def primary(self, row, role):
        shared = self.shared_task_pools if row.type in (0, 1) else None
        if shared is not None and row.file_path in shared:
            first_line, previous = shared[row.file_path]
            return {**previous, "status": "reused", "first_status": previous["status"],
                    "first_registration_line": first_line}
        result, _ = self.read(row, row.file_path, role)
        if shared is not None and result["status"] in ("parsed", "missing"):
            shared[row.file_path] = row.line_1based, result
        return result

    def ordinary(self, row, result):
        primary = self.primary(row, "teaching_pool" if row.type == 2 else "dynamic_pool")
        result["primary"] = primary
        status = primary.get("first_status", primary["status"])
        if status not in ("parsed", "missing"):
            result["branch"] = "primary_not_verified"
            return result
        result["branch"] = "continue_with_empty_primary" if status == "missing" else "continue_after_primary"
        if row.type == 2:
            quest, _ = self.read(row, row.string_parameter_path, "rookie_quest")
            result["secondary"].append(quest)
        return result

    def holiday(self, row, result):
        index, records = self.read(row, row.file_path, "holiday_index")
        result["primary"] = index
        leaves = result["holiday_leaves"]
        if index["status"] != "parsed":
            result["branch"] = "skip_missing_holiday_index" if index["status"] == "missing" else "holiday_index_not_verified"
            return result

        for record in records:
            leaf = _holiday_target(record, self.calendar_year, self.prior_lunar_ids)
            if leaf["status"] == "eligible":
                read, _ = self.read(row, leaf["path"], "holiday_leaf")
                leaf["status"] = read["status"]
                leaf["member"] = read
            leaves.append(leaf)

        if not any(leaf["status"] in ("parsed", "missing") for leaf in leaves):
            result["branch"] = "skip_no_verified_holiday_leaf"
            return result
        result["branch"] = "continue_after_holiday_index"
        lunar, _ = self.read(row, LUNAR_PATH, "lunar_map")
        info, _ = self.read(row, row.string_parameter_path, "holiday_info")
        result["secondary"].extend((lunar, info))
        return result

    def registration(self, row):
        result = {"registration_line": row.line_1based, "type": row.type,
                  "primary": None, "secondary": [], "holiday_leaves": []}
        if row.type == 4:
            return self.holiday(row, result)
        return self.ordinary(row, result)


def read_interlocution_secondary(resources, startup, *, calendar_year, prior_lunar_ids=None):
    """Consume InterlocutionStartup.rows in order and return only read metadata.

    prior_lunar_ids, when supplied, identifies lookups already known to yield a
    nonzero date in the requested context before the holiday scan.
    """
    if type(calendar_year) is not int or not 1 <= calendar_year <= 9999:
        raise ValueError("calendar_year must be a calendar year")
    if prior_lunar_ids is not None:
        prior_lunar_ids = frozenset(prior_lunar_ids)
        if any(type(value) is not int or value == 0 for value in prior_lunar_ids):
            raise ValueError("prior_lunar_ids must contain nonzero integer IDs")
    reader = _SecondaryRead(resources, calendar_year, prior_lunar_ids)
    registrations = [reader.registration(row) for row in startup.rows]
    return {"scope": "offline_interlocution_secondary_metadata", "primary_registration_status": startup.status,
            "calendar_year": calendar_year, "prior_lunar_mapping": "unavailable" if prior_lunar_ids is None else "supplied",
            "registrations": registrations, "read_order": reader.read_order}
