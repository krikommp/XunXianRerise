import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_scene_catalog import FixtureResources
from world_data import WorldData
from startup_scripts import preload_script_requests, startup_script_report
from startup_script_dispatch import startup_dispatch_fixture
from startup_scene_timer import _TimerQueue
from scene_timer_state_fixture import FixtureScene
from scene_player_entry_fixture import FixturePlayer, _read_entry_guards
from resident_scene_timer import ResidentSceneTimer
from resident_world_clock import ResidentWorldClock
from startup_script_dependencies import startup_script_dependencies
from script_source_inventory import _preprocessor_context
from text_resources import load_script


class StartupScriptTests(unittest.TestCase):
    def test_lexical_conditions_keep_directive_lines_and_outer_guard(self):
        source = ('/* #include "commented.h" */\n#ifndef HEADER\n#define HEADER\n'
                  '#ifdef FEATURE\n#include "feature.h"\n#else\n#include "other.h"\n'
                  '#endif\n#include "common.h"\n#endif\n')
        includes, _, errors, guard = _preprocessor_context(source)
        self.assertEqual(list(includes), [5, 7, 9])
        self.assertEqual([frame["branch"]["directive"] for frame in includes[5]], ["ifndef", "ifdef"])
        self.assertEqual([frame["branch"]["directive"] for frame in includes[7]], ["ifndef", "else"])
        self.assertEqual(guard, {"macro": "HEADER", "opening_line": 2, "definition_line": 3, "closing_line": 10})
        self.assertEqual(errors, [])

    def test_inline_guard_terminator_is_distinct_from_quoted_text(self):
        text = '#ifndef HEADER\n#define HEADER\n#define TEXT "#endif"\n#define FINAL 1#endif\n'
        _, directives, errors, guard = _preprocessor_context(text)
        self.assertEqual(directives[2]["operand"], 'TEXT "#endif"')
        self.assertEqual(directives[-2]["operand"], "FINAL 1")
        self.assertEqual(directives[-1], {"line": 4, "directive": "endif", "operand": "", "inline_raw": "#endif"})
        self.assertEqual(guard["closing_line"], 4)
        self.assertEqual(errors, [])

    def test_static_dependency_graph_keeps_repeated_edges_and_diagnoses_gaps(self):
        scripts = {
            "scene/root.c": load_script("scene/root.c", b'#include "../a.h"\n#include "../a.h"\n'
                                        b'#include PATH_MACRO\n#include "../../escaped.h"\n'),
            "a.h": load_script("a.h", b'#include "scene/root.c"\n#include "absent.h"\n'
                               b'#include "broken.h"\n#include "extra.inc"\n'),
        }
        projection = {"state": "collected", "server_request": {
            "phase": "after_preload", "slot": 14, "state": "static_candidate",
            "sources": [{"path": "scene/root.c"}],
            "selected_registration": {"flag_value": 1},
        }, "scenes": [], "source_errors": {"script/broken.h": "decode failed"}}
        result = startup_script_dependencies(projection, scripts, {path: {} for path in scripts},
                                             visible_paths={*scripts, "broken.h", "extra.inc"})
        root = result["roots"]["scene/root.c"]
        self.assertEqual(root["files_in_first_visit_order"], ["scene/root.c", "a.h"])
        self.assertEqual(root["cycle_edges"], [{"source": "a.h", "line": 1, "candidate": "scene/root.c"}])
        self.assertEqual(result["include_statuses"], {"resolved": 3, "unresolved_operand": 1,
                         "outside_script_root": 1, "missing": 1, "source_unreadable": 1, "source_not_indexed": 1})

    def test_due_observation_resolves_current_instance_and_consumes_missing_target(self):
        snapshot = SimpleNamespace(configured_preload={}, data=SimpleNamespace(scripts={}))
        with (patch("resident_scene_timer.scene_timer_input", return_value={"state": "resolved", "delay_steps": 1}),
              patch("resident_scene_timer.scene_timer_state_input", return_value={"state": "resolved"})):
            instances = {4: ({"scene_id": 71}, None)}
            timer = ResidentSceneTimer(snapshot, instances)
        clock = ResidentWorldClock()
        timer.observe(1000, clock.advance(1000))

        del instances[4]
        dispatch, = timer.observe(1040, clock.advance(1040))
        self.assertEqual(dispatch["arguments"], [4])
        self.assertEqual(timer.summary()["dispatch_outcome"], "instance_unavailable")
        self.assertIsNone(timer.observation_for(4))
        self.assertEqual(timer.summary()["pending_timers"], 0)
        self.assertEqual(timer.observe(1080, clock.advance(1080)), [])

    def test_reports_static_dispatch_and_mount_source_after_load(self):
        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] += b"callbacks\t149\tcallbacks\t0\t0\t0\t0*0*1\n"
        area_types = "*".join(["3"] * 16 + ["4"])
        resources.files["mb", "index_list.txt"] += f"areas\t121\tareas\t1\t1\t0\t{area_types}\n".encode("ascii")
        area = ["first", "101", "exit ", *([""] * 13), "1"]
        resources.files["mb", "areas.txt"] = ("header\n" + "\t".join(area) + "\n").encode("ascii")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        declarations = ["**id", "permission", "key", *(["void Probe()"] * 26)]
        parameters = ["", "", "iPlayerID位置", *(["0"] * 26)]

        def registration(key, name, active=None):
            return [str(key), "0", name, *("1" if active == i else "0" for i in range(26))]

        records = [declarations, parameters, registration(1, "s_server", 14),
                   registration(2, "S_SERVER"), registration(3, "c_north", 25),
                   registration(4, "c_south"), registration(5, "c_missing", 25)]
        resources.files["mb", "callbacks.txt"] = "".join("\t".join(row) + "\n" for row in records).encode("gb18030")
        scene_rows = [["map", str(key), "", "1", *([""] * 27), token]
                      for key, token in enumerate(("north", "south", "missing", "", "../invalid"), 1)]
        resources.files["mb", "scn/scn_info.txt"] = ("header\n" + "".join(
            "\t".join(row) + "\n" for row in scene_rows
        )).encode("ascii")
        for path in ("s_server.c", "scripts/c_north.c", "c_south.c"):
            resources.files["script", path] = b"void Probe() {}\n"

        world = WorldData.load(resources, (121, 123, 149), ())
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            report = startup_script_report(world)
            self.assertEqual(report["state"], "collected", report)
            server = report["server"]
            self.assertEqual(server["selected_registration"]["script_key"], "s_server")
            self.assertEqual(server["registration_matches"], 2)
            self.assertEqual(server["sources"][0]["matching_definitions"], [{"path": "s_server.c", "line": 1}])
            self.assertEqual(server["state"], "static_candidate")
            self.assertTrue(all(value is None for value in server["engine"].values()))
            self.assertEqual([entry["state"] for entry in report["scenes"]],
                             ["static_candidate", "disabled", "source_missing", "no_module", "invalid_module_token"])
            self.assertEqual(report["scenes"][0]["sources"][0]["resource"]["origin"], "script/scripts/c_north.c")

            selected = [{"scene_id": 1, "scene_table_path": "scn/scn_info.txt", "scene_row": 2}]
            preload = preload_script_requests(world.main, world.scripts, world.script_sources, selected,
                                              preload_returns=False)
            self.assertIsNone(preload["server_request"])
            scene, = preload["scenes"]
            region, = scene["area_requests"]
            self.assertEqual((region["connection_key"], region["source"]["raw"], region["state"]),
                             ("a_exit ", "exit ", "registration_missing"))
            self.assertEqual(region["arguments"], [{"name": "scene_auto_id", "value": None},
                                                  {"name": "area_id", "value": 101}])

    def test_dispatch_fixture_continues_after_ordinary_resource_failure(self):
        candidates = [{"scene_id": 4, "resource_load": {"status": "skipped"}},
                      {"scene_id": 5, "resource_load": {"status": "resource_load_failed"}}]
        server = {"connection_key": "s_Server", "slot": 14, "arguments": [], "state": "static_candidate"}
        report = {"candidates": candidates, "script_requests": {"state": "collected", "scenes": [],
                                                               "server_request": server}}
        fixture = startup_dispatch_fixture(report)
        for replay in fixture["cases"]:
            with self.subTest(case=replay["case"]):
                self.assertEqual([row["event"] for row in replay["events"]],
                                 ["candidate_skipped", "scene_id_indexed", "candidate_resource_failed",
                                  "candidate_id_rolled_back", "preload_returned", "script_request", "startup_continued"])
        candidates[1]["resource_load"]["status"] = "native_missing_resource_assertion"
        assertion = startup_dispatch_fixture(report)
        self.assertEqual([row["event"] for row in assertion["cases"][0]["events"]],
                         ["candidate_skipped", "scene_id_indexed", "resource_assertion_boundary"])

    def test_timer_zero_delay_and_integer_zero_are_valid(self):
        queue = _TimerQueue(40)
        received = []
        submission = queue.add(1000, 0, "fixture", "void Record(int)", (0,), queue_accepts=True)
        self.assertEqual(submission["due_tick"], 1000)
        self.assertEqual(received, [])
        resolver = lambda *_: ("called", received.append)
        self.assertEqual(queue.poll(999, resolver), [])
        self.assertEqual(len(queue.poll(1000, resolver)), 1)
        self.assertEqual(queue.poll(1000, resolver), [])
        self.assertEqual(received, [0])

    def test_timer_wrap_and_same_tick_order(self):
        queue = _TimerQueue(40)
        for steps, argument in ((1, 0), (1, 9), (2, 10)):
            queue.add(0xfffffff0, steps, "fixture", "void Record(int)", (argument,), queue_accepts=True)
        received, id_views = [], []

        def resolve(*_):
            id_views.append(sorted(queue.published_ids))
            return "called", received.append

        self.assertEqual(queue.poll(23, resolve), [])
        self.assertEqual([item["timer_id"] for item in queue.poll(24, resolve)], [1, 2])
        self.assertEqual(id_views, [[2, 3], [3]])
        self.assertEqual(queue.poll(63, resolve), [])
        self.assertEqual([item["timer_id"] for item in queue.poll(64, resolve)], [3])
        self.assertEqual(received, [0, 9, 10])

    def test_scene_dword_allocates_only_for_valid_slots(self):
        scene = FixtureScene(901, 71, False)
        self.assertFalse(scene.set_word(100, 999))
        self.assertIsNone(scene.words)
        self.assertTrue(scene.set_word(1, -1))
        self.assertEqual(scene.word(1), 0xffffffff)
        self.assertFalse(scene.set_word(1, -1))
        self.assertEqual(scene.word(2), 0)

    def test_player_entry_guards_leave_scene_words_unread_on_early_return(self):
        scene = FixtureScene(901, 71, True)
        players = {11: FixturePlayer(901, loaded=False)}
        result = _read_entry_guards({901: scene}, players, 901, 11, True, 1, 999)
        self.assertEqual(result, {"state": "player_unavailable"})
        players[11].loaded = True
        result = _read_entry_guards({901: scene}, players, 901, 11, False, 1, 999)
        self.assertEqual(result, {"state": "definition_missing"})
        self.assertIsNone(scene.words)
        result = _read_entry_guards({901: scene}, players, 901, 11, True, 1, 999)
        self.assertEqual((result["state"], result["flag_read"]), ("flag_not_enabled", 0))
        self.assertEqual(len(scene.words), 100)


if __name__ == "__main__":
    unittest.main()
