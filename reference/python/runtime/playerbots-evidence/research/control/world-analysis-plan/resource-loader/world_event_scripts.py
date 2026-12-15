"""Resolve resident world-event script references by callback phase."""

from collections import Counter
from pathlib import Path, PurePosixPath
import re
import sys

if Path(__file__).is_file():
    _plan = Path(__file__).resolve().parent.parent
    sys.path[:0] = [str(_plan / directory) for directory in ("binding-results", "script-registration")]

from binding_results import BindingResults, _integer_cell
from read_table import parse_int
from script_registration import ScriptRegistration, TABLE_ID as REGISTRATION_TABLE
from table_loader import AmbiguousRow, MissingRow, row_key


EVENT_TABLE = 3
EVENT_TYPE_COLUMN = 3
SCRIPT_EVENT_TYPE = 3
ACTIVITY_TABLE = 415
DESCRIPTION_COLUMN = 17
METHOD_COLUMN = 7
MODULE_COLUMN = 2
PHASES = {"join": (16, 37), "begin": (15, 34), "step": (15, 35), "end": (15, 36)}
ASCII_SPACE = " \t\n\r\v\f"
DECIMAL_PREFIX = re.compile(r"[+-]?[0-9]+")


def _participation(event, activities):
    raw = event.cells[DESCRIPTION_COLUMN] if len(event.cells) > DESCRIPTION_COLUMN else None
    result = {"description": {"column": DESCRIPTION_COLUMN, "raw": raw, "id": None}, "method": None}
    if raw is None:
        return {**result, "status": "description_column_missing"}
    try:
        key = parse_int(raw) if raw else 0
    except ValueError:
        return {**result, "status": "invalid_description_id"}
    result["description"]["id"] = key
    if key == 0:
        return {**result, "status": "description_zero"}
    if activities is None or not activities.members:
        return {**result, "status": "activity_table_unavailable"}
    if activities.registration.key_column != 1:
        return {**result, "status": "unexpected_activity_key_column"}
    try:
        row = activities.row(key)
    except AmbiguousRow:
        return {**result, "status": "activity_ambiguous"}
    except MissingRow:
        return {**result, "status": "activity_missing"}
    method = row.cells[METHOD_COLUMN] if len(row.cells) > METHOD_COLUMN else None
    result["method"] = {"path": row.path, "line": row.line, "column": METHOD_COLUMN,
                        "raw": method, "value": None}
    if method is None:
        return {**result, "status": "method_column_missing"}
    if activities.column_types[METHOD_COLUMN:METHOD_COLUMN + 1] != (0,):
        return {**result, "status": "unexpected_method_type"}
    token = method.strip(ASCII_SPACE)
    prefix = DECIMAL_PREFIX.match(token)
    try:
        value = parse_int(prefix.group()) if prefix else 0
    except ValueError:
        return {**result, "status": "invalid_method"}
    if token and prefix is None:
        result["method"]["conversion"] = "no_decimal_prefix"
    elif prefix and prefix.end() < len(token):
        result["method"]["conversion"] = "decimal_prefix"
    result["method"]["value"] = value
    if value == 0:
        result["notification"] = {"activity_description_id_u16": key & 0xFFFF}
    return {**result, "status": {0: "notify", 1: "script"}.get(value, "other_method")}


def _reference(events, registrations, activities, sources, callback, event_id, phase):
    column, _ = PHASES[phase]
    result = {"event_id": event_id, "registration_id": None, "registration": None,
              "sources": [], "callback": None}
    try:
        row = events.row(event_id)
    except AmbiguousRow:
        return {**result, "status": "event_ambiguous"}
    except MissingRow:
        return {**result, "status": "event_missing"}
    raw = row.cells[column] if len(row.cells) > column else None
    result["event"] = {"path": row.path, "line": row.line, "column": column, "raw": raw}
    if phase == "join":
        result["participation"] = _participation(row, activities)
    else:
        type_raw = row.cells[EVENT_TYPE_COLUMN] if len(row.cells) > EVENT_TYPE_COLUMN else None
        result["event"]["type_raw"] = type_raw
        if type_raw is None:
            return {**result, "status": "event_type_missing"}
        try:
            event_type = parse_int(type_raw)
        except ValueError:
            return {**result, "status": "invalid_event_type"}
        if event_type != SCRIPT_EVENT_TYPE:
            return {**result, "status": "event_type_not_applicable"}
    if raw is None:
        return {**result, "status": "column_missing"}
    if raw == "":
        return {**result, "status": "empty_reference"}
    try:
        registration_id = parse_int(raw if phase == "join" else raw.partition("*")[0])
    except ValueError:
        return {**result, "status": "invalid_reference"}
    result["registration_id"] = registration_id
    if phase == "join" and registration_id == 0:
        return {**result, "status": "zero_reference"}
    if registrations is None:
        return {**result, "status": "registration_table_unavailable"}
    try:
        registered = registrations.row(registration_id)
    except AmbiguousRow:
        return {**result, "status": "registration_ambiguous"}
    except MissingRow:
        return {**result, "status": "registration_missing"}
    module = registered.cells[MODULE_COLUMN] if len(registered.cells) > MODULE_COLUMN else None
    result["registration"] = {"path": registered.path, "line": registered.line, "column": MODULE_COLUMN,
                              "module": module}
    if not module or module != module.strip() or any(char in module for char in "/\\\0"):
        return {**result, "status": "invalid_module"}
    result["sources"] = list(sources.get(module, ()))
    result["callback"] = callback(module)
    return {**result, "status": {0: "source_missing", 1: "source_found"}.get(len(result["sources"]), "source_ambiguous")}


def world_event_script_report(world, event_ids=(), *, phase="join"):
    """Read only loaded rows and loaded source provenance, in event table order."""
    if phase not in PHASES:
        raise ValueError(f"unknown world-event script phase: {phase!r}")
    _, slot = PHASES[phase]
    scope = "participation" if phase == "join" else phase
    result = {"scope": f"static_world_event_{scope}_script_references", "events": [], "statuses": {},
              "tables": {"events": world.dynamic.table_info(EVENT_TABLE),
                         "registrations": world.main.table_info(REGISTRATION_TABLE)}}
    activities = None
    if phase == "join":
        result["tables"]["activities"] = world.main.table_info(ACTIVITY_TABLE)
        activities = world.main.manager.tables.get(ACTIVITY_TABLE)
    events = world.dynamic.manager.tables.get(EVENT_TABLE)
    if events is None or not events.members:
        return {**result, "status": "event_table_unavailable"}
    registrations = world.main.manager.tables.get(REGISTRATION_TABLE)
    if registrations is not None and not registrations.members:
        registrations = None
    if events.registration.key_column != 1 or (registrations is not None and registrations.registration.key_column != 0):
        return {**result, "status": "unexpected_key_column"}
    bindings = None
    if registrations is not None:
        try:
            registration = ScriptRegistration(registrations, world.scripts)
            registration.slot(slot)
        except (ValueError, IndexError) as exc:
            result["callback_metadata_error"] = str(exc)
        else:
            bindings = BindingResults(registration)

    def callback(module):
        if bindings is None:
            return {"slot": slot, "state": "metadata_unavailable"}
        if not module.isascii():
            return {"slot": slot, "state": "unsupported_connection_key"}
        bound = bindings.query(module, slot)
        selected = bound["selected"]
        return {"slot": slot, "column": bound["column"], "declaration": bound["declaration"],
                "state": selected["state"] if selected else "connection_unresolved",
                "selection": bound["selection"],
                "selected_registration": selected["row_key"] if selected else None,
                "registrations": [{field: row[field] for field in ("line", "row_key", "script_key", "flag_raw")}
                                  for row in bound["registrations"]],
                "candidate_paths_for_selected_key": list(selected["source_paths"]) if selected else []}

    sources = {}
    for path in sorted(world.scripts):
        candidate = PurePosixPath(path)
        if candidate.suffix == ".c":
            sources.setdefault(candidate.stem, []).append({"path": path, "resource": world.script_sources[path]})
    selected = tuple(event_ids) or tuple(events.by_key)
    rows = [_reference(events, registrations, activities, sources, callback, event_id, phase) for event_id in selected]
    if phase == "join":
        result["participation_statuses"] = dict(Counter(row["participation"]["status"] for row in rows
                                                        if "participation" in row))
    return {**result, "status": "loaded", "events": rows, "statuses": dict(Counter(row["status"] for row in rows))}


def world_event_end_index(world, event_ids=(), *, events=None):
    """Index physical type-3 rows and both lookups behind the end callback request."""
    return _ordered_event_script_index(world, event_ids, events, ("end",))


def world_event_phase_index(world, event_ids=(), *, events=None):
    """Index the shared scene-independent inputs for all three type-3 callbacks."""
    return _ordered_event_script_index(world, event_ids, events, ("begin", "step", "end"))


def _step_interval(row, column):
    raw = row.cells[column] if len(row.cells) > column else None
    minutes = _integer_cell(raw) if raw else None
    if raw is None:
        kind = "missing"
    elif not raw:
        kind = "empty"
    elif minutes is None:
        kind = "unverified_integer_range"
    else:
        kind = "positive" if minutes > 0 else "negative" if minutes < 0 else "zero"
    return {"column": column, "raw": raw, "minutes": minutes, "kind": kind,
            "interval_seconds": minutes * 60 if kind == "positive" else None}


def _ordered_event_script_index(world, event_ids, events, phases):
    combined = len(phases) > 1
    if events is None:
        events = world.dynamic.manager.tables.get(EVENT_TABLE)
    registered = world.main.manager.tables.get(REGISTRATION_TABLE)
    scope = "static_world_event_phase_index" if combined else "static_world_event_end_index"
    result = {"scope": scope, "events": [], "registrations": {},
              "tables": {"events": list(events.members) if events is not None else [],
                         "registrations": list(registered.members) if registered is not None else []}}
    if events is None or not events.members:
        return {**result, "status": "event_table_unavailable"}
    if registered is None or not registered.members:
        return {**result, "status": "registration_table_unavailable"}
    if events.registration.key_column != 1 or registered.registration.key_column != 0:
        return {**result, "status": "unexpected_key_column"}
    column, _ = PHASES["end"]
    interval_column = 9
    if events.type_code(column) != 4:
        return {**result, "status": "unexpected_parameter_column_type"}
    if combined and events.type_code(interval_column) != 0:
        return {**result, "status": "unexpected_interval_column_type"}
    try:
        registration = ScriptRegistration(registered, world.scripts)
        slots = {phase: registration.slot(PHASES[phase][1]) for phase in phases}
    except (ValueError, IndexError) as exc:
        return {**result, "status": "callback_metadata_unavailable", "detail": str(exc)}
    bindings = BindingResults(registration)
    numeric = {}
    # Numeric lookup visits both metadata rows, unlike the connection registry.
    for row in registered.records:
        key = _integer_cell(row.cells[0]) if row.cells else None
        if key is not None and key >= 0:
            numeric.setdefault(key, []).append(row)
    modules = {}

    def connection_for(module, slot_id):
        if not module.isascii() or "\0" in module:
            return {"selection": "unsupported_connection_key", "selected": None,
                    "registrations": [], "source_candidates": []}
        cache_key = module.lower(), slot_id
        if cache_key not in modules:
            binding = bindings.query(module, slot_id)
            matched = binding["selected"]
            candidates = []
            if matched is not None:
                query = registration.query(matched["script_key"], slot_id)
                candidates = [{**item, "resource": world.script_sources[item["script_path"]]}
                              for item in query["source_candidates"]]
            modules[cache_key] = {"selection": binding["selection"], "selected": matched,
                                  "registrations": binding["registrations"], "source_candidates": candidates}
        return modules[cache_key]

    def resolve(key):
        rows = numeric.get(key, ())
        selected = rows[-1] if rows else None
        module = selected.cells[MODULE_COLUMN] if selected and len(selected.cells) > MODULE_COLUMN else ""
        resolution = {"state": "registration_hit" if rows else "registration_missing", "numeric_rows": [
            {"path": row.path, "line": row.line,
             "module": row.cells[MODULE_COLUMN] if len(row.cells) > MODULE_COLUMN else None} for row in rows
        ], "selected_numeric_row": selected.line if selected else None, "module": module}
        connections = {phase: connection_for(module, slot.slot) for phase, slot in slots.items()}
        if combined:
            resolution["connections"] = connections
        else:
            resolution["connection"] = connections["end"]
        return resolution

    selected_ids = set(event_ids)
    by_id = result["registrations"]
    for row in events.records:
        event_id = row_key(row, events.registration.key_column)
        enabled = row.cells[2] if len(row.cells) > 2 else None
        kind = row.cells[3] if len(row.cells) > 3 else None
        if _integer_cell(kind) != SCRIPT_EVENT_TYPE or (selected_ids and event_id not in selected_ids):
            continue
        raw = row.cells[column] if len(row.cells) > column else None
        first = raw.partition("*")[0] if raw else None
        key = _integer_cell(first) if first is not None else None
        if first is None:
            state = "empty_parameters"
        elif key is None:
            state = "unverified_integer_range"
        else:
            if key not in by_id:
                by_id[key] = resolve(key)
            state = by_id[key]["state"]
        item = {"path": row.path, "line": row.line, "event_id": event_id, "enabled_raw": enabled,
                "type_raw": kind, "parameters_raw": raw, "first_token": first,
                "registration_id": key, "reference_status": state,
                "callback_arguments": [event_id] if key is not None and event_id is not None else None}
        if combined:
            item["step_interval"] = _step_interval(row, interval_column)
        result["events"].append(item)
    slot_info = {phase: {"id": slot.slot, "column": slot.column, "declaration": slot.declaration}
                 for phase, slot in slots.items()}
    result.update(status="loaded", total_event_records=len(events.records),
                  reference_statuses=dict(Counter(row["reference_status"] for row in result["events"])))
    if combined:
        result["slots"] = slot_info
    else:
        result["slot"] = slot_info["end"]
    return result
