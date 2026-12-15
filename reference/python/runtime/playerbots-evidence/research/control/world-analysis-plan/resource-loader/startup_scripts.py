"""Project the archived startup callback requests without evaluating scripts."""

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path, PurePosixPath
import sys

if Path(__file__).is_file():
    _plan = Path(__file__).resolve().parent.parent
    sys.path[:0] = [str(_plan / directory) for directory in ("binding-results", "script-registration")]

from binding_results import BindingResults
from read_table import parse_int
from script_registration import ScriptRegistration, TABLE_ID
from scene_areas import AREA_TABLE, SCENE_TABLE, SceneAreaIndex

SCENE_MODULE_COLUMN = 31
SCENE_SLOT = 25
AREA_ALIAS_COLUMN = 2
AREA_SLOT = 7
SERVER_SLOT = 14


def _request(registration, bindings, script_sources, key, slot):
    bound = bindings.query(key, slot)
    selected = bound["selected"]
    result = {"connection_key": key, "slot": slot, "declaration": bound["declaration"],
              "selected_registration": None, "source_status": "not_resolved", "sources": [],
              "engine": {"compile_return": None, "lookup_return": None, "slot_value": None, "executed": None}}
    if selected is None:
        return {**result, "state": "registration_missing"}
    result["selected_registration"] = {field: selected[field] for field in (
        "path", "line", "row_key", "script_key", "flag_raw", "flag_value"
    )}
    result["registration_matches"] = len(bound["registrations"])
    inspected = registration.query(selected["script_key"], slot)
    result["source_status"] = inspected["source_status"]
    result["sources"] = [
        {"path": candidate["script_path"], "status": candidate["status"],
         "resource": script_sources.get(candidate["script_path"]),
         "matching_definitions": [
             {"path": symbol["path"], "line": symbol["line"]}
             for symbol in candidate["symbols"] if symbol["definition"] and symbol["signature_matches"]
         ]}
        for candidate in inspected["source_candidates"]
    ]
    if selected["state"] in ("disabled", "slot_absent", "flag_conversion_unverified", "declaration_missing"):
        state = selected["state"]
    elif not result["sources"]:
        state = "source_missing"
    elif len(result["sources"]) > 1:
        state = "source_ambiguous"
    elif result["sources"][0]["status"] == "definition_found":
        state = "static_candidate"
    else:
        state = "declaration_unresolved"
    return {**result, "state": state}


def _make_request(table, scripts, script_sources, slots, *, include_metadata=False):
    registration = ScriptRegistration(table, scripts)
    metadata = {slot: registration.slot(slot) for slot in slots}
    bindings = BindingResults(registration)

    @lru_cache(maxsize=None)
    def request(key, slot):
        result = _request(registration, bindings, script_sources, key, slot)
        if include_metadata:
            result.update(registration_column=metadata[slot].column, player_argument_raw=metadata[slot].player_argument_raw)
        return result

    return request


def startup_script_report(world):
    """Describe archived requests and source candidates using only resident data."""
    main = world.main
    status = {str(key): main.table_info(key) for key in (TABLE_ID, SCENE_TABLE)}
    result = {"scope": "static_startup_script_requests", "tables": status, "server": None, "scenes": []}
    table = main.manager.tables.get(TABLE_ID)
    scenes = main.manager.tables.get(SCENE_TABLE)
    if table is None:
        return {**result, "state": "registration_unavailable"}
    try:
        request = _make_request(table, world.scripts, world.script_sources, (SCENE_SLOT, SERVER_SLOT))
    except (ValueError, IndexError) as exc:
        return {**result, "state": "invalid_registration", "detail": str(exc)}
    result["server"] = {"phase": "after_scene_preload", **request("s_Server", SERVER_SLOT)}
    if scenes is None or not scenes.members:
        return {**result, "state": "scene_table_unavailable"}
    if scenes.registration.key_column != 1 or scenes.invalid_keys or scenes.ambiguous:
        return {**result, "state": "invalid_scene_table"}
    for scene_id, row in scenes.by_key.items():
        token = row.cells[SCENE_MODULE_COLUMN] if len(row.cells) > SCENE_MODULE_COLUMN else None
        try:
            scene_type = parse_int(row.cells[3])
        except (ValueError, IndexError):
            scene_type = None
        scene = {"scene_id": scene_id, "scene_type": scene_type,
                 "preload_candidate": scene_type in (1, 33), "phase": "on_scene_build",
                 "source": {"path": row.path, "line": row.line, "column": SCENE_MODULE_COLUMN, "raw": token}}
        if not token:
            scene["state"] = "no_module" if token == "" else "column_missing"
        elif (not token.isascii() or token.strip() != token or any(char in token for char in "/\\\0")):
            scene["state"] = "invalid_module_token"
        else:
            scene.update(request("c_" + token, SCENE_SLOT))
        result["scenes"].append(scene)
    result["scene_states"] = dict(Counter(entry["state"] for entry in result["scenes"]))
    return {**result, "state": "collected"}


def _build_request(row, column, prefix, slot, phase, request, by_basename, target):
    token = row.cells[column] if len(row.cells) > column else None
    result = {"phase": phase, "slot": slot,
              "source": {"path": row.path, "line": row.line, "column": column, "raw": token}}
    if not token:
        return {**result, "state": "no_module" if token == "" else "column_missing"}
    if not token.isascii() or "\0" in token:
        return {**result, "state": "invalid_module_token"}
    key = prefix + token
    argument_name = "scene_table_id" if slot == SCENE_SLOT else "area_id"
    return {**result, **request(key, slot), "source_files": by_basename.get(key.lower(), []),
            "arguments": [{"name": "scene_auto_id", "value": None}, {"name": argument_name, "value": target}]}


def preload_script_requests(tables, scripts, script_sources, loaded_candidates, *, preload_returns):
    """Project scene construction requests in preload and business-area order."""
    manager = tables.manager
    scenes, areas, registrations = (manager.tables.get(key) for key in (SCENE_TABLE, AREA_TABLE, TABLE_ID))
    result = {"scope": "static_preload_script_requests", "scenes": [], "server_request": None}
    if any(table is None or not table.members or tables.missing_members.get(table.registration.table_id)
           for table in (scenes, areas, registrations)):
        return {**result, "state": "required_table_unavailable"}
    try:
        request = _make_request(registrations, scripts, script_sources, (SCENE_SLOT, AREA_SLOT, SERVER_SLOT),
                                include_metadata=True)
    except (ValueError, IndexError) as exc:
        return {**result, "state": "invalid_registration", "detail": str(exc)}
    scene_rows = {(row.path, row.line): row for row in scenes.records}
    area_index = SceneAreaIndex.from_tables(scenes, areas)
    result["table_sources"] = {str(table.registration.table_id): table.members for table in (scenes, areas, registrations)}
    by_basename = defaultdict(list)
    for path, source in sorted(script_sources.items()):
        physical = PurePosixPath(path)
        if physical.suffix.lower() == ".c":
            by_basename[physical.stem.lower()].append({"path": path, **source})
    for candidate in loaded_candidates:
        scene_id = candidate["scene_id"]
        row = scene_rows[candidate["scene_table_path"], candidate["scene_row"]]
        scene = {"scene_id": scene_id, "scene_table_path": row.path, "scene_row": row.line,
                 "scene_request": _build_request(row, SCENE_MODULE_COLUMN, "c_", SCENE_SLOT,
                                                 "after_scene_weather", request, by_basename, scene_id),
                 "area_requests": []}
        area_list = area_index.scenes.get(scene_id)
        if area_list is None:
            scene["area_state"] = "area_mapping_unavailable"
        else:
            scene["area_state"] = "partial" if area_list.missing else "collected"
            scene["missing_area_ids"] = area_list.missing
            scene["area_requests"] = [
                {"area_id": area_id, **_build_request(area, AREA_ALIAS_COLUMN, "a_", AREA_SLOT,
                                                      "after_area_initial_refresh", request, by_basename, area_id)}
                for area_id, area in area_list.registered
            ]
        result["scenes"].append(scene)
    if preload_returns:
        result["server_request"] = {"phase": "after_preload", "arguments": [], **request("s_Server", SERVER_SLOT),
                                    "source_files": by_basename.get("s_server", [])}
    return {**result, "state": "collected"}
