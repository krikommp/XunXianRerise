"""Project world-event notice candidates without choosing or dispatching messages."""

from collections import Counter

from table_loader import AmbiguousRow, MissingRow, row_key
from scene_areas import AREA_TABLE
from world_event_scripts import EVENT_TABLE, SCRIPT_EVENT_TYPE, _integer_cell


NOTICE_COLUMNS = {"begin": 10, "step": 12, "end": 11}
SCOPE_COLUMN = 13
AREA_SCENE_COLUMN = 16
CLIENT_TEXT_TABLE = 28
CLIENT_TEXT_COLUMN = 1
SCOPE_MODES = {0: "default_broadcast", 1: "scene_instances", 2: "host_routes", 3: "scene_areas"}


def _cell(row, column):
    return row.cells[column] if len(row.cells) > column else None


def _scope(row, areas):
    raw = _cell(row, SCOPE_COLUMN)
    result = {"column": SCOPE_COLUMN, "raw": raw, "mode": None, "arguments": [], "targets": []}
    if not raw:
        return {**result, "state": "missing_column" if raw is None else "empty"}
    mode, *arguments = (_integer_cell(part) for part in raw.split("*"))
    result.update(mode=mode, arguments=arguments, state=SCOPE_MODES.get(mode, "unsupported_mode"))
    for value in arguments if mode in (1, 2, 3) else ():
        target = {"id": value}
        if value is None:
            target["state"] = "unverified_integer_range"
        elif mode == 1:
            target.update(state="scene_lookup_required", scene_id=value)
        elif mode == 2:
            target.update(state="host_route", signed_route=((value + 2**15) & 0xffff) - 2**15)
        elif areas is None or not areas.members:
            target["state"] = "area_table_unavailable"
        elif areas.registration.key_column != 1 or areas.type_code(AREA_SCENE_COLUMN) != 4:
            target["state"] = "unexpected_area_table_schema"
        else:
            try:
                area = areas.row(value)
            except AmbiguousRow:
                target["state"] = "area_ambiguous"
            except MissingRow:
                target["state"] = "area_missing"
            else:
                owners = _cell(area, AREA_SCENE_COLUMN)
                scene = _integer_cell(owners.partition("*")[0]) if owners else 0
                target.update(state="scene_area_lookup_required", scene_id=scene, owner_scenes_raw=owners,
                              area_path=area.path, area_line=area.line)
        result["targets"].append(target)
    return result


def _notice(row, column, scope):
    raw = _cell(row, column)
    tokens = raw.split("*") if raw else ()
    candidates = []
    for ordinal, text in enumerate(tokens):
        value = _integer_cell(text)
        client_key = value & 0xffff if value is not None and value > 0 else None
        if value is None:
            request = "unverified_integer_range"
        elif value <= 0:
            request = "nonpositive_id"
        elif scope["mode"] not in SCOPE_MODES:
            request = "scope_unavailable"
        else:
            request = "configured_scope"
        candidates.append({"ordinal": ordinal, "raw": text, "id": value,
                           "client_text_key": client_key, "request_state": request})
    state = "missing_column" if raw is None else "configured" if candidates else "empty"
    return {"column": column, "raw": raw, "state": state, "candidates": candidates}


def _client_text_index(table, keys):
    if table is None or not table.members:
        return {"status": "table_unavailable", "members": [], "entries": {}}
    result = {"members": list(table.members), "column": CLIENT_TEXT_COLUMN, "entries": {}}
    if table.registration.key_column != 0:
        return {**result, "status": "unexpected_table_schema"}
    for key in sorted(keys):
        try:
            row = table.row(key)
        except AmbiguousRow:
            result["entries"][key] = {"state": "ambiguous"}
        except MissingRow:
            result["entries"][key] = {"state": "missing"}
        else:
            text = _cell(row, CLIENT_TEXT_COLUMN)
            result["entries"][key] = {"state": "resolved" if text is not None else "missing_column",
                                      "path": row.path, "line": row.line, "text_raw": text, "text_read": text or "",
                                      "display_columns_raw": {str(column): _cell(row, column) for column in (2, 3)}}
    return {**result, "status": "loaded"}


def world_event_notice_index(events, event_ids=(), *, areas=None, client_tables=None):
    result = {"scope": "offline_world_event_notice_inputs", "events": [],
              "event_table": list(events.members) if events is not None else []}
    if events is None or not events.members:
        return {**result, "status": "event_table_unavailable"}
    if events.registration.key_column != 1 or any(events.type_code(col) != 4
                                                  for col in (*NOTICE_COLUMNS.values(), SCOPE_COLUMN)):
        return {**result, "status": "unexpected_table_schema"}

    selected = set(event_ids)
    for row in events.records:
        kind = _cell(row, 3)
        if _integer_cell(kind) != SCRIPT_EVENT_TYPE:
            continue
        event_id = row_key(row, events.registration.key_column)
        if selected and event_id not in selected:
            continue
        scope = _scope(row, areas)
        result["events"].append({
            "event_id": event_id, "path": row.path, "line": row.line,
            "enabled_raw": _cell(row, 2), "type_raw": kind, "script_parameters_raw": _cell(row, 15),
            "scope_field": scope,
            "notices": {phase: _notice(row, column, scope) for phase, column in NOTICE_COLUMNS.items()},
        })

    counts = {phase: dict(Counter(len(row["notices"][phase]["candidates"]) for row in result["events"]))
              for phase in NOTICE_COLUMNS}
    if client_tables is not None:
        keys = {item["client_text_key"] for row in result["events"] for notice in row["notices"].values()
                for item in notice["candidates"] if item["client_text_key"] is not None}
        text = client_tables.manager.tables.get(CLIENT_TEXT_TABLE)
        result["client_text"] = _client_text_index(text, keys)
    return {**result, "status": "loaded", "total_event_records": len(events.records),
            "candidate_count_distribution": counts}
