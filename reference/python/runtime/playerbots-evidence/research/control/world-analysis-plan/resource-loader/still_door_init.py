"""Resolve an initial door request from one archived immediate still dispatch."""

from read_table import parse_int
from table_loader import MissingRow, MissingTable

DOOR_TEMPLATE_TABLES = (87, 503, 504)


def _row_source(table_id, key, row):
    return {"table_id": table_id, "key": key, "path": row.path, "line": row.line}


def initial_still_door_request(dispatch, tables):
    records = dispatch["records"]
    if len(records) != 1 or records[0]["status"] != "dispatch_inputs" or len(records[0]["attempts"]) != 1:
        raise ValueError("door fixture requires one ordinary immediate still dispatch")
    record = records[0]
    return still_door_request(dispatch, record, record["attempts"][0], tables)


def still_door_request(dispatch, record, attempt, tables):
    marker = attempt["source_marker"]
    if marker is None or marker["position"] is None:
        raise ValueError("door fixture requires a resolved source marker position")
    template_id = attempt["arguments"]["template_id"]
    still = tables.table(87).row(template_id)
    if len(still.cells) <= 5 or parse_int(still.cells[4] or "0") != 7:
        raise ValueError("selected still template is not a type 7 door")
    leaf_id = parse_int(still.cells[5].split("*", 1)[0])
    leaf = tables.table(503).row(leaf_id)
    if len(leaf.cells) <= 3 or not leaf.cells[2]:
        raise ValueError("selected door leaf has no usable door name or initialization field")
    default_state_id = parse_int(leaf.cells[3] or "0")
    state = 0
    state_source = None
    if default_state_id:
        try:
            default = tables.table(504).row(default_state_id)
        except (MissingRow, MissingTable):
            pass
        else:
            if len(default.cells) <= 3:
                raise ValueError("selected door initialization state has no state value")
            state = parse_int(default.cells[3] or "0")
            state_source = _row_source(504, default_state_id, default)
    return {
        "scope": "offline_still_door_initial_request", "scene_id": dispatch["scene_id"],
        "area_id": dispatch["area_id"], "refresh_key": dispatch["refresh_key"], "refresh_line": record["physical_line"],
        "marker_alias": attempt["arguments"]["marker_alias"], "marker_position": marker["position"],
        "still": _row_source(87, template_id, still), "door_leaf": _row_source(503, leaf_id, leaf),
        "default_state_key": default_state_id, "state_source": state_source,
        "name": leaf.cells[2], "initial_state": state, "closed": state == 0,
    }
