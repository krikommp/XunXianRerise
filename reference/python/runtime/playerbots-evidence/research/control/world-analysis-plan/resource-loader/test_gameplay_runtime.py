from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

LOADER_DIR = Path(__file__).resolve().parent
if str(LOADER_DIR) not in sys.path:
    sys.path.insert(0, str(LOADER_DIR))
from gameplay_runtime import (
    S_DQ_DUOQI_NUM_A, S_DQ_DUOQI_NUM_B,
    SCN_FLAG_DOOR, SCN_FLAG_FLOOR, SCN_FLAG_FLOOR_ID, SCN_FLAG_KILLS, SCN_FLAG_MODE_LINE,
    init_tower_floor, record_tower_kill, score_duoqi_flag, step_tower_floor,
)
from resident_scene_timer import SceneTempState


def make_tables():
    t1693 = {
        201: SimpleNamespace(cells=("201", "3580*3581", "14128*14131", "40*180")),
        202: SimpleNamespace(cells=("202", "3587*3586", "14132*14135", "40*180")),
    }
    t831 = {
        1: SimpleNamespace(cells=("example", "1", "", "", "", "", "", "", "1*2", "20")),
    }
    t830 = {
        1: SimpleNamespace(cells=("", "1", "1", "4", "", "3001")),
        2: SimpleNamespace(cells=("", "2", "2", "4", "", "3002")),
    }
    mapping = {1693: t1693, 831: t831, 830: t830}
    return SimpleNamespace(table=lambda table_id: SimpleNamespace(row=mapping[table_id].__getitem__))


class GameplayRuntimeTests(unittest.TestCase):
    def test_duoqi_flag_scoring_and_early_exits(self):
        tables = make_tables()
        temp = SceneTempState()

        self.assertEqual(score_duoqi_flag(tables, temp, ai_group=201, area_id=3580, has_flag=False)["state"],
                         "no_flag_state")
        self.assertEqual(score_duoqi_flag(tables, temp, ai_group=201, area_id=9999)["state"],
                         "area_not_in_scoring_list")

        first = score_duoqi_flag(tables, temp, ai_group=201, area_id=3580)
        self.assertEqual((first["state"], first["score_added"], first["score_a"], first["talk_id"]),
                         ("scored", 40, 40, 44048))
        second = score_duoqi_flag(tables, temp, ai_group=201, area_id=3581)
        self.assertEqual((second["score_after"], second["score_a"]), (220, 220))
        third = score_duoqi_flag(tables, temp, ai_group=202, area_id=3586)
        self.assertEqual((third["score_after"], third["score_b"], third["talk_id"]), (180, 180, 44081))
        self.assertEqual((temp.word(S_DQ_DUOQI_NUM_A), temp.word(S_DQ_DUOQI_NUM_B)), (220, 180))

    def test_zhenyaota_floor_progression_and_teammate_guard(self):
        tables = make_tables()
        temp = SceneTempState()

        init = init_tower_floor(tables, temp, tower_id=1, player_gids=[1001, 1002])
        self.assertEqual((init["floor"], init["last_floor"], init["mode_line"], init["door"]), (1, 2, 3001, 0))
        self.assertEqual(step_tower_floor(tables, temp)["state"], "door_closed")

        self.assertEqual(record_tower_kill(temp, require_kills=2)["state"], "kill_recorded")
        opened = record_tower_kill(temp, require_kills=2)
        self.assertEqual((opened["state"], opened["door"], temp.word(SCN_FLAG_DOOR)), ("door_opened", 1, 1))

        blocked = step_tower_floor(
            tables, temp,
            players_status={1001: {"life": 2, "is_dead": False}, 1002: {"life": 1, "is_dead": True}},
        )
        self.assertEqual((blocked["state"], blocked["talk_id"]), ("teammate_dead_blocked", 5823))

        advanced = step_tower_floor(
            tables, temp,
            players_status={1001: {"life": 2, "is_dead": False}, 1002: {"life": 1, "is_dead": False}},
        )
        self.assertEqual((advanced["state"], advanced["floor"], advanced["floor_id"], advanced["mode_line"], advanced["door"]),
                         ("advanced_floor", 2, 2, 3002, 0))
        self.assertEqual((temp.word(SCN_FLAG_FLOOR), temp.word(SCN_FLAG_FLOOR_ID),
                          temp.word(SCN_FLAG_MODE_LINE), temp.word(SCN_FLAG_KILLS)),
                         (2, 2, 3002, 0))

        self.assertEqual(record_tower_kill(temp, require_kills=1)["state"], "door_opened")
        self.assertEqual(step_tower_floor(tables, temp)["state"], "already_at_last_floor")
