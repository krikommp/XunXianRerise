from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

LOADER_DIR = Path(__file__).resolve().parent
sys.path[:0] = [
    str(LOADER_DIR),
    str(LOADER_DIR.parent / "synthetic-lifecycle"),
    str(LOADER_DIR.parent / "batch2-table-loader"),
    str(LOADER_DIR.parent / "batch1-table-reader"),
    str(LOADER_DIR.parent.parent),
]
from lifecycle_fixture import Placement, SceneInstance, SyntheticLifecycle
from resident_scene_timer import ResidentSceneTimer, SceneTempState
from resident_world_clock import ResidentWorldClock
from table_loader import MissingRow


class ResidentWorldClockTests(unittest.TestCase):
    def test_stop_does_not_initialize_or_advance_clock_and_pause_advances_only_clock(self):
        clock = ResidentWorldClock()
        self.assertIsNone(clock.advance(1000, stopped=True)["logical_tick_ms"])
        self.assertEqual(clock.advance(1000)["state"], "clock_initialized")
        self.assertEqual(clock.advance(1039)["state"], "waiting")
        paused = clock.advance(1040, paused=True)
        self.assertEqual((paused["logical_tick_ms"], paused["logic_entries"], paused["total_world_steps"]), (1040, 1, 0))
        self.assertEqual(clock.advance(1080, stopped=True)["logical_tick_ms"], 1040)
        self.assertEqual(clock.advance(1080)["total_world_steps"], 1)

    def test_signed_wrap_and_catchup_limit(self):
        clock = ResidentWorldClock()
        clock.advance(0xfffffff0)
        self.assertEqual(clock.advance(23)["state"], "waiting")
        self.assertEqual(clock.advance(24)["world_steps"], 1)
        capped = clock.advance(1024, cap_sample=1030)
        self.assertEqual((capped["state"], capped["logic_entries"], capped["logical_tick_ms"]),
                         ("catchup_capped", 11, 1030))
        rebased = clock.advance(2031)
        self.assertEqual((rebased["state"], rebased["logic_entries"], rebased["logical_tick_ms"]),
                         ("clock_resynchronized", 1, 2071))
        self.assertEqual(clock.advance(2000)["state"], "waiting")

    def test_first_poll_can_step_when_initial_and_current_samples_differ(self):
        clock = ResidentWorldClock()
        self.assertEqual(clock.advance(1040, first_sample=1000)["world_steps"], 1)

    def test_rejects_invalid_samples(self):
        clock = ResidentWorldClock()
        for value in (True, -1, 2**32, 40.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                clock.advance(value)


class ResidentSceneTimerStateTests(unittest.TestCase):
    def test_scene_temp_state_lazy_allocation_and_setter_semantics(self):
        state = SceneTempState()
        self.assertEqual(state.word(1), 0)
        self.assertIsNone(state.words)
        self.assertEqual(state.read_word(1), 0)
        self.assertIsNotNone(state.words)
        self.assertTrue(state.set_word(1, 999))
        self.assertEqual(state.word(1), 999)
        self.assertFalse(state.set_word(1, 999))
        self.assertIsNone(state.word(100))
        self.assertFalse(state.set_word(-1, 5))

    def _make_timer(self, *, missing_row=False):
        def row(key):
            if missing_row:
                raise MissingRow("missing")
            return SimpleNamespace(key=key)

        snapshot = SimpleNamespace(
            configured_preload={},
            data=SimpleNamespace(
                main=SimpleNamespace(manager=SimpleNamespace(tables={23: SimpleNamespace(row=row)})),
                scripts={},
                script_sources={},
            ),
        )
        scene = SimpleNamespace(
            entry=SimpleNamespace(scene_id=71, directory="fb_shichang"),
            business_areas=SimpleNamespace(effective_ids=[2127]),
        )
        by_instance = {1: ({"scene_id": 71}, scene)}
        temp_states = {1: SceneTempState()}
        instance = SceneInstance(71, "local")
        lifecycle = SyntheticLifecycle([instance])
        timer_source = {"state": "resolved", "delay_steps": 10}
        callback_source = {"state": "resolved", "constants": {"slot": {"value": 1}, "value": {"value": 999}}}
        entry_source = {"state": "resolved", "delay_steps": 2, "definition": {"table_id": 23, "row_key": 481}}
        with patch("resident_scene_timer.scene_timer_input", return_value=timer_source), patch(
            "resident_scene_timer.scene_timer_state_input", return_value=callback_source
        ), patch("resident_scene_timer.scene_player_entry_input", return_value=entry_source):
            timer = ResidentSceneTimer(snapshot, by_instance, temp_states=temp_states, lifecycle=lifecycle)
        return timer, temp_states[1], lifecycle, instance

    def test_timer_mutates_scene_temp_word_and_entry_guard_observes_before_and_after(self):
        timer, temp, lifecycle, instance = self._make_timer()
        handle = lifecycle.create("actor-1")
        lifecycle.enter(handle, Placement(instance, (10.0, 0.0, 20.0)))
        clock = ResidentWorldClock()

        step0 = clock.advance(1000)
        timer.observe(1000, step0)
        timer.schedule_player_entry(1000, 1, "actor-1")

        # At 1080 ms (2 steps = 80 ms), entry guard fires before startup timer (10 steps = 400 ms).
        step1 = clock.advance(1080)
        timer.observe(1080, step1)
        self.assertEqual(timer.entry_observations[-1]["state"], "flag_not_enabled")
        self.assertEqual(timer.entry_observations[-1]["flag_read"], 0)
        self.assertEqual(temp.word(1), 0)

        # At 1400 ms (10 steps = 400 ms), startup timer writes 999 to slot 1.
        step2 = clock.advance(1400)
        timer.observe(1400, step2)
        self.assertEqual(temp.word(1), 999)
        self.assertEqual(timer.observation["state_write"]["after"], 999)
        self.assertTrue(timer.observation["state_write"]["setter_return"])

        # Subsequent entry guard sees flag == 999 -> guards_passed.
        timer.schedule_player_entry(1400, 1, "actor-1")
        step3 = clock.advance(1480)
        timer.observe(1480, step3)
        self.assertEqual(timer.entry_observations[-1]["state"], "guards_passed")
        self.assertEqual(timer.entry_observations[-1]["flag_read"], 999)

        # Removed actor before due tick -> player_unavailable.
        timer.schedule_player_entry(1480, 1, "actor-1")
        lifecycle.remove(handle)
        step4 = clock.advance(1560)
        timer.observe(1560, step4)
        self.assertEqual(timer.entry_observations[-1]["state"], "player_unavailable")
