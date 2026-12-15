"""Run extracted gameplay state transitions against loaded world tables and scene temp words."""

from read_table import parse_int
from table_loader import AmbiguousRow, MissingRow, MissingTable


GAMEPLAY_TABLES = (830, 831, 1693)

DUOQI_TABLE = 1693
PK_GROUP_1 = 201
PK_GROUP_2 = 202
S_DQ_DUOQI_NUM_A = 54
S_DQ_DUOQI_NUM_B = 55
TALK_ID_A = 44048
TALK_ID_B = 44081
DQ_DK_AREA_COL = 1
DQ_DK_SCORE_COL = 3

TABLE_TOWER = 831
TABLE_FLOOR = 830
SCN_FLAG_TOWER = 1
SCN_FLAG_FLOOR = 2
SCN_FLAG_NUM_PLAYERS = 3
SCN_FLAG_GID1 = 4
SCN_FLAG_GID2 = 5
SCN_FLAG_LAST_FLOOR = 9
SCN_FLAG_FLOOR_ID = 15
SCN_FLAG_AREA = 16
SCN_FLAG_DOOR = 18
SCN_FLAG_MODE = 19
SCN_FLAG_MODE_LINE = 20
SCN_FLAG_KILLS = 23
SCN_FLAG_REQUIRE = 25
TALK_ID_TEAMMATE_DEAD = 5823


def _split_ints(raw):
    if not raw:
        return []
    return [parse_int(token) for token in raw.split("*") if token != ""]


def score_duoqi_flag(tables, temp_state, *, ai_group, area_id, has_flag=True):
    if not has_flag:
        return {"state": "no_flag_state"}
    try:
        row = tables.table(DUOQI_TABLE).row(ai_group)
    except (MissingTable, MissingRow, AmbiguousRow):
        return {"state": "table_row_missing", "ai_group": ai_group}
    areas = _split_ints(row.cells[DQ_DK_AREA_COL] if len(row.cells) > DQ_DK_AREA_COL else "")
    if area_id not in areas:
        return {"state": "area_not_in_scoring_list", "ai_group": ai_group, "area_id": area_id}
    idx = areas.index(area_id)
    scores = _split_ints(row.cells[DQ_DK_SCORE_COL] if len(row.cells) > DQ_DK_SCORE_COL else "")
    score = scores[idx] if idx < len(scores) else 0
    if score <= 0:
        return {"state": "nonpositive_score", "ai_group": ai_group, "area_id": area_id, "array_index": idx}
    if ai_group == PK_GROUP_1:
        slot, talk_id = S_DQ_DUOQI_NUM_A, TALK_ID_A
    elif ai_group == PK_GROUP_2:
        slot, talk_id = S_DQ_DUOQI_NUM_B, TALK_ID_B
    else:
        return {"state": "unsupported_group", "ai_group": ai_group}
    before = temp_state.word(slot)
    temp_state.set_word(slot, before + score)
    return {
        "state": "scored",
        "ai_group": ai_group,
        "area_id": area_id,
        "array_index": idx,
        "score_added": score,
        "slot": slot,
        "score_before": before,
        "score_after": temp_state.word(slot),
        "score_a": temp_state.word(S_DQ_DUOQI_NUM_A),
        "score_b": temp_state.word(S_DQ_DUOQI_NUM_B),
        "talk_id": talk_id,
        "cleared_states": ["StateID_HavedFlag", 40343],
        "clear_casual_box": True,
    }


def _floor_ids(tower_row):
    raw = tower_row.cells[8] if len(tower_row.cells) > 8 else ""
    floors = _split_ints(raw)
    if not floors:
        raise ValueError("tower definition has no floor list")
    return floors


def _apply_floor_row(tables, temp_state, floor_num, floor_id):
    row = tables.table(TABLE_FLOOR).row(floor_id)
    area = parse_int(row.cells[2])
    mode = parse_int(row.cells[3])
    mode_line = parse_int(row.cells[5])
    temp_state.set_word(SCN_FLAG_FLOOR, floor_num)
    temp_state.set_word(SCN_FLAG_FLOOR_ID, floor_id)
    temp_state.set_word(SCN_FLAG_AREA, area)
    temp_state.set_word(SCN_FLAG_MODE, mode)
    temp_state.set_word(SCN_FLAG_MODE_LINE, mode_line)
    temp_state.set_word(SCN_FLAG_DOOR, 0)
    temp_state.set_word(SCN_FLAG_KILLS, 0)
    temp_state.set_word(SCN_FLAG_REQUIRE, 0)
    return area, mode, mode_line


def init_tower_floor(tables, temp_state, *, tower_id, player_gids):
    if not isinstance(player_gids, (list, tuple)) or not 1 <= len(player_gids) <= 2:
        raise ValueError("player_gids must contain 1 or 2 integer GIDs")
    if any(type(gid) is not int or gid <= 0 for gid in player_gids):
        raise ValueError("player GIDs must be positive integers")
    tower_row = tables.table(TABLE_TOWER).row(tower_id)
    floors = _floor_ids(tower_row)
    temp_state.set_word(SCN_FLAG_TOWER, tower_id)
    temp_state.set_word(SCN_FLAG_LAST_FLOOR, len(floors))
    temp_state.set_word(SCN_FLAG_NUM_PLAYERS, len(player_gids))
    temp_state.set_word(SCN_FLAG_GID1, player_gids[0])
    temp_state.set_word(SCN_FLAG_GID2, player_gids[1] if len(player_gids) == 2 else 0)
    area, mode, mode_line = _apply_floor_row(tables, temp_state, 1, floors[0])
    return {
        "state": "tower_initialized",
        "tower_id": tower_id,
        "floor": 1,
        "last_floor": len(floors),
        "floor_id": floors[0],
        "area": area,
        "mode": mode,
        "mode_line": mode_line,
        "door": 0,
    }


def record_tower_kill(temp_state, *, require_kills):
    if type(require_kills) is not int or require_kills <= 0:
        raise ValueError("require_kills must be a positive integer")
    temp_state.set_word(SCN_FLAG_REQUIRE, require_kills)
    kills = temp_state.word(SCN_FLAG_KILLS) + 1
    temp_state.set_word(SCN_FLAG_KILLS, kills)
    if kills >= require_kills:
        temp_state.set_word(SCN_FLAG_DOOR, 1)
    door = temp_state.word(SCN_FLAG_DOOR)
    return {
        "state": "door_opened" if door == 1 else "kill_recorded",
        "kills": kills,
        "require_kills": require_kills,
        "door": door,
    }


def step_tower_floor(tables, temp_state, *, players_status=None):
    if temp_state.word(SCN_FLAG_DOOR) != 1:
        return {"state": "door_closed"}
    floor = temp_state.word(SCN_FLAG_FLOOR)
    last_floor = temp_state.word(SCN_FLAG_LAST_FLOOR)
    if floor >= last_floor:
        return {"state": "already_at_last_floor", "floor": floor, "last_floor": last_floor}
    if temp_state.word(SCN_FLAG_NUM_PLAYERS) == 2:
        status_map = players_status or {}
        for gid in (temp_state.word(SCN_FLAG_GID1), temp_state.word(SCN_FLAG_GID2)):
            info = status_map.get(gid)
            if info is None or info.get("life", 0) < 1 or info.get("is_dead", False):
                return {"state": "teammate_dead_blocked", "talk_id": TALK_ID_TEAMMATE_DEAD}
    tower_id = temp_state.word(SCN_FLAG_TOWER)
    floors = _floor_ids(tables.table(TABLE_TOWER).row(tower_id))
    next_floor = floor + 1
    next_floor_id = floors[next_floor - 1]
    area, mode, mode_line = _apply_floor_row(tables, temp_state, next_floor, next_floor_id)
    return {
        "state": "advanced_floor",
        "floor": next_floor,
        "last_floor": last_floor,
        "floor_id": next_floor_id,
        "area": area,
        "mode": mode,
        "mode_line": mode_line,
        "door": 0,
    }
