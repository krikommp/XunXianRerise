import hashlib
import io
import json
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from build_resource_app import build
from configured_world import DEFAULT_ENTRY, PAYLOAD, TRADE_ENTRY, open_configured_world
from world_snapshot import WorldSnapshot
from preload_refresh import configured_host_type, configured_preload_report
from test_scene_catalog import HEIGHT, INDEX, FixtureResources
from travel_resource_index import mark_line_records


class TravelLineTests(unittest.TestCase):
    def test_keeps_duplicate_aliases_and_waypoint_order(self):
        root = ET.fromstring("""
            <Root><Mark><Lines>
                <value><Alias>other</Alias></value>
                <value><Alias>route</Alias><Points>
                    <value><Pos>{1,2,3}</Pos></value>
                    <value><Alias>change</Alias><Param>next</Param><Pos>{nan,0,0}</Pos></value>
                </Points></value>
                <value><Alias>route</Alias><Points /></value>
            </Lines></Mark></Root>
        """)
        first, second = mark_line_records(root, {"route"})
        self.assertEqual((first["index"], second["index"]), (1, 2))
        self.assertEqual([point["position"] for point in first["points"]], [[1, 2, 3], None])
        self.assertEqual(first["points"][1]["parameter"], "next")
        self.assertEqual(second["points"], [])


class ConfiguredPreloadTests(unittest.TestCase):
    def make_resources(self, *rows):
        fields = ["1", "0", "4", "0"] + ["0"] * 34
        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] = INDEX.replace(b"1*0*4*0", "*".join(fields).encode("ascii"))
        raw_rows = ["\t".join([directory, "17", "", "33", *("" for _ in range(33)), *host])
                    for directory, host in rows]
        resources.files["mb", "scn/scn_info.txt"] = ("header\n" + "\n".join(raw_rows) + "\n").encode("ascii")
        return resources

    def test_route_scans_duplicate_keys_and_advances_after_missing_height(self):
        resources = self.make_resources(("Missing", [""]), ("OtherLine", ["9"]), ("SameKey", []))
        config = {"server_type_settings": [], "server_index_settings": [{"value": "1"}]}
        report = configured_preload_report(nullcontext(resources), config)
        rows = report["candidates"]
        self.assertEqual([row["scene_id"] for row in rows], [17, 17, 17])
        self.assertEqual([row["host_column_status"] for row in rows], ["empty_cell", "read", "missing_column"])
        self.assertEqual([row["resource_load"]["status"] for row in rows],
                         ["resource_load_failed", "skipped", "resource_load_failed"])
        self.assertEqual([path for space, path in resources.reads if space == "scn"],
                         ["Missing/area/height.float", "SameKey/area/height.float"])

    def test_missing_rectangle_stops_later_scene_reads(self):
        resources = self.make_resources(("Incomplete", ["0"]), ("Later", ["0"]))
        resources.files["scn", "Incomplete/area/height.float"] = HEIGHT
        config = {"server_type_settings": [], "server_index_settings": [{"value": "1"}]}
        report = configured_preload_report(nullcontext(resources), config)
        self.assertEqual(report["status"], "native_missing_resource_assertion")
        self.assertEqual([row["resource_load"]["status"] for row in report["candidates"]],
                         ["native_missing_resource_assertion", "not_reached"])
        self.assertNotIn(("scn", "Later/area/height.float"), resources.reads)

    def test_positive_host_index_mismatch_rejects_before_mounting(self):
        config = {"server_type_settings": [{"value": "9"}], "server_index_settings": [{"value": "1"}]}
        report = configured_preload_report(None, config)
        self.assertEqual((report["status"], report["candidates"]), ("host_configuration_rejected", []))

    def test_snapshot_projects_routed_preload_from_its_already_loaded_tables(self):
        resources = self.make_resources(("WrongLine", ["9"]), ("OnLine", ["0"]))
        config = {"server_type_settings": [], "server_index_settings": [{"value": "1"}]}
        with patch("preload_refresh.project_preload_scripts") as project:
            snapshot = WorldSnapshot.load(resources, main_ids=(123,), preload_host=configured_host_type(config))
        report, tables, sources = project.call_args.args
        self.assertIs(report, snapshot.configured_preload)
        self.assertIs(tables, snapshot.data.main)
        self.assertIs(sources()[0], snapshot.data.scripts)
        self.assertEqual([row["resource_load"]["status"] for row in report["candidates"]],
                         ["skipped", "resource_load_failed"])
        self.assertEqual([path for space, path in resources.reads if space == "scn"],
                         ["OnLine/area/height.float"])
        self.assertEqual(resources.reads.count(("mb", "scn/scn_info.txt")), 1)


def fixture():
    kinds = "*".join(["3"] * 16 + ["4"])
    row = ["test", "8", "district"] + [""] * 13 + ["12"]
    return {
        "mb/index_list.txt": ("header\nareas\t121\tareas\t1\t1\t0\t" + kinds +
                              "\nscenes\t123\tscenes\t1\t1\t0\t3*0*3*0\n"),
        "mb/areas.txt": "header\n" + "\t".join(row) + "\n",
        "mb/scenes.txt": "header\nfirst\t12\tunused\t1\nmissing\t13\tunused\t33\n",
        "mb/server/area_refresh/district.txt": (
            "刷新ID\t脚本别名\t角色ID\t最小刷新时间\t最大刷新时间\t玩家影响\t数量\t基准入口点\n"
            "1\tname\t1000\t0\t0\t0\t1\tposition\n"),
        "dynamicmb/index_list.txt": "header\n",
        "resource/scn/first/mark.xml": (
            "<Root><Mark><Nodes><value><Alias>position</Alias><Pos>{1,2,3}</Pos></value>"
            "</Nodes></Mark></Root>"),
    }


class SnapshotTests(unittest.TestCase):
    def test_table_info_distinguishes_unavailable_members_and_present_empty_tables(self):
        from test_scene_catalog import FixtureResources
        from world_data import TableSet

        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] = (
            b"header\n"
            b"missing\t1\tmissing\t0\t1\t0\t0\n"
            b"partial\t2\tgood*missing\t0\t1\t0\t0\n"
            b"empty\t3\tempty\t0\t1\t0\t0\n"
            b"filtered\t4\tmissing\t0\t1\t3\t0\n"
            b"bad\t5\tinvalid\t0\t1\t0\t0\n"
        )
        resources.files["mb", "good.txt"] = b"id\n3\n"
        resources.files["mb", "empty.txt"] = b"id\n"
        resources.files["mb", "invalid.txt"] = b"id\n\x81"
        tables = TableSet.load(resources, "mb", (1, 2, 3, 4, 5, 6))
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            self.assertEqual([tables.table_info(key)["status"] for key in range(1, 8)],
                             ["missing_members", "partial", "empty", "filtered_side", "load_error",
                              "unregistered", "not_selected"])
            info = tables.table_info(1)
            self.assertEqual((info["missing_members"], info["records"], info["indexed_keys"]), (["missing.txt"], 0, 0))
            self.assertEqual(info["registration"]["requested_members"], ("missing.txt",))
            self.assertEqual(tables.table_info(2)["records"], 1)
            self.assertEqual(tables.manager.raw(2, 3, 0), "3")

    def test_interlocution_named_member_is_resident_and_keeps_reference_failures(self):
        from test_scene_catalog import FixtureResources
        from interlocution import CONFIG_PATH

        resources = FixtureResources("")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        self.assertEqual(WorldSnapshot.load(resources).interlocution.status, "missing")
        config = ("mb", CONFIG_PATH)
        resources.files[config] = b"header\n\x81"
        self.assertEqual(WorldSnapshot.load(resources).interlocution.status, "invalid_config")
        rows = [(0, "mb/pool.txt", ""), (1, "mb/pool.txt", ""), (2, "mb/absent.txt", "mb/options.txt"),
                (3, "mb/../escape", ""), (5, "mb/rejected.txt", "")]
        resources.files[config] = ("header\n" + "".join(
            "\t".join([str(kind), path, option, *(["0"] * 14)]) + "\n" for kind, path, option in rows
        )).encode("ascii")
        resources.files["mb", "pool.txt"] = b"opaque pool"
        resources.files["mb", "options.txt"] = b"opaque options"
        loaded = WorldSnapshot.load(resources).interlocution
        self.assertEqual(resources.reads.count(("mb", "pool.txt")), 1)
        self.assertNotIn(("mb", "../escape"), resources.reads)
        self.assertNotIn(("mb", "rejected.txt"), resources.reads)
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            result = loaded.summary()
        self.assertEqual((result["status"], result["registration_count"]), ("partial", 4))
        self.assertEqual(result["registrations"][2]["string_parameter_path"], "mb/options.txt")
        self.assertEqual(result["references"]["mb/absent.txt"]["status"], "missing")
        self.assertEqual(result["references"]["mb/../escape"]["status"], "invalid_reference")
        self.assertEqual(result["rejected_rows"][0]["line"], 6)

    def test_interlocution_cold_start_reads_secondary_members_in_order(self):
        from test_scene_catalog import FixtureResources
        from interlocution import CONFIG_PATH
        from interlocution_secondary import LUNAR_PATH

        resources = FixtureResources("")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        resources.files["mb", CONFIG_PATH] = ("header\n" + "".join(
            "\t".join([str(kind), path, option, *(["0"] * 14)]) + "\n"
            for kind, path, option in ((0, "mb/pool.txt", ""), (1, "mb/pool.txt", ""),
                                       (4, "mb/index.txt", "mb/info.txt"))
        )).encode("ascii")
        resources.files.update({
            ("mb", "pool.txt"): b"id\n1\n",
            ("mb", "index.txt"): b"solar\tlunar\tpath\n2009-1-1\t\tmb/solar.txt\n\t1\tmb/lunar.txt\n",
            ("mb", "solar.txt"): b"id\n1\n",
            ("mb", LUNAR_PATH[3:]): b"id\tlunar\tyear\tdate\n1\t1\t2010\t1-5\n",
            ("mb", "info.txt"): b"header\n",
        })
        result = WorldSnapshot.load(resources, interlocution_year=2010)
        names = [CONFIG_PATH, "pool.txt", "index.txt", "solar.txt", LUNAR_PATH[3:], "info.txt"]
        self.assertEqual([path for ns, path in resources.reads if ns == "mb" and path in names], names)
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            first, duplicate, holiday = result.interlocution_secondary["registrations"]
            self.assertEqual(first["primary"]["logical_records"], 1)
            self.assertEqual(duplicate["primary"]["status"], "reused")
            self.assertEqual([leaf["status"] for leaf in holiday["holiday_leaves"]],
                             ["parsed", "skipped_lunar_map_unavailable"])
            self.assertEqual(holiday["secondary"][0]["records_in_year_window"], 1)
        self.assertNotIn(("mb", "lunar.txt"), resources.reads)

        del resources.files["mb", "index.txt"]
        resources.reads.clear()
        missing = WorldSnapshot.load(resources, interlocution_year=2010)
        holiday = missing.interlocution_secondary["registrations"][-1]
        self.assertEqual(holiday["branch"], "skip_missing_holiday_index")
        self.assertEqual(missing.interlocution.references["mb/info.txt"]["status"], "not_attempted")
        self.assertNotIn(("mb", "info.txt"), resources.reads)
        self.assertNotIn(("mb", LUNAR_PATH[3:]), resources.reads)

    def test_startup_word_lists_are_independent_and_respect_dynamic_switch(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("Map\t1\t\t1\n")
        resources.files["mb", "index_list.txt"] += b"Version\t267\tetc/version\t0\t1\t0\t0*1*1\n"
        resources.files["mb", "etc/version.txt"] = b"id\tvalue\tdescription\n1\t3.0\tversion\n2\t1\tlocale\n"
        resources.files["dynamicmb", "index_list.txt"] = b"header\nDefines\t22\tdefine\t0\t1\t0\t0*0\n"
        resources.files["mb", "etc/badword.txt"] = b'// comment\r\n "alpha" \r\nalpha\r\n""\r\n"beta"'
        dynamic = ("dynamicmb", "badword.txt")
        resources.files[dynamic] = b"gamma"
        resources.files["dynamicmb", "define.txt"] = b"id\tvalue\n154\t0\n"
        snapshot = WorldSnapshot.load(resources, character_encoding="ASCII")
        self.assertEqual(snapshot.startup_word_lists["dynamic"].status, "skipped")
        self.assertNotIn(dynamic, resources.reads)
        self.assertEqual(snapshot.startup_locale["value"], 1)
        self.assertEqual(snapshot.startup_locale["source"]["path"], "etc/version.txt")
        self.assertEqual(snapshot.startup_word_lists["main"].table.rows, ("alpha", "alpha", "beta"))
        resources.files["dynamicmb", "define.txt"] = b"id\tvalue\n154\t1\n"
        for data, status in ((None, "missing"), (b"", "empty_file"), (b"\t\r\ngamma", "blank_first_line"),
                             (b"// comment\r\n", "no_words"), (b"valid\r\n\x81", "invalid_encoding"),
                             ("甲".encode("GBK"), "loaded")):
            if data is None:
                del resources.files[dynamic]
            else:
                resources.files[dynamic] = data
            snapshot = WorldSnapshot.load(resources, character_encoding="ASCII")
            self.assertEqual(snapshot.startup_word_lists["dynamic"].status, status)
            self.assertEqual(snapshot.startup_word_lists["main"].status, "loaded")
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            self.assertEqual(snapshot.startup_word_lists["dynamic"].table.rows, ("甲",))
        resources.files["mb", "etc/version.txt"] = b"id\tvalue\n1\t3.0\n"
        self.assertEqual(WorldSnapshot.load(resources).startup_locale["status"], "row_missing")

    def test_startup_character_table_status_and_resident_membership(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("Map\t1\t\t1\n")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        key = ("mb", "etc/goodchar.txt")
        absent = WorldSnapshot.load(resources).startup_characters
        self.assertEqual(absent.status, "missing")
        for raw, status in ((b"", "empty_file"), (b"// ignore\r\n", "no_characters"),
                            (b"A\r\n\x81\n", "invalid_encoding")):
            resources.files[key] = raw
            result = WorldSnapshot.load(resources).startup_characters
            self.assertEqual(result.status, status)
            self.assertFalse(result.table and result.table.characters)
        resources.files[key] = " // 注释\r\n A0\t\r\n中字A\r\n".encode("gbk")
        snapshot = WorldSnapshot.load(resources)
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            good = snapshot.startup_characters
            self.assertEqual(good.status, "loaded")
            self.assertEqual(good.table.characters, frozenset("A0中字"))
            self.assertEqual((good.table.data_lines, good.table.comment_lines), (2, 1))

    def test_navigation_preload_keeps_loading_after_a_scene_failure(self):
        from test_scene_catalog import FixtureResources, HEIGHT
        from test_scene_resources import mesh_fixture

        resources = FixtureResources("Broken\t1\t\t1\nReady\t2\t\t33\n")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        for directory in ("Broken", "Ready"):
            prefix = f"{directory}/area/"
            resources.files.update({
                ("scn", f"{directory}/mark.xml"): b"<Root><Mark><Nodes/></Mark></Root>",
                ("scn", prefix + "height.float"): HEIGHT,
                ("scn", prefix + "recttree.drt"): b"drt" + struct.pack("<QHHHBB", 1 << 63, 0, 0, 4096, 2, 0),
                ("scn", prefix + "sitelist.txt"): b"00001 pos[1,2]\n-1 1\n",
                ("scn", prefix + "relation.dar"): b"dar",
            })
        resources.files["scn", "Ready/area/00001.dnm"] = mesh_fixture(reverse=0)
        resources.files["scn", "Broken/area/00001.dnm"] = b"dnm"
        snapshot = WorldSnapshot.load(resources, preload=True, navigation=True)
        self.assertIn(("scn", "Ready/area/relation.dar"), resources.reads)
        self.assertNotIn(("scn", "Broken/area/relation.dar"), resources.reads)
        self.assertEqual(resources.reads.count(("scn", "Broken/area/height.float")), 1)
        with patch.object(resources, "read", side_effect=AssertionError("read after startup")):
            failed = snapshot.scenes[1].summary()["navigation"]
            self.assertEqual((failed["status"], failed["reason"], failed["path"]),
                             ("failed", "invalid_component", "area/00001.dnm"))
            with self.assertRaisesRegex(LookupError, "Broken/area/00001.dnm"):
                snapshot.navigation(1)
            self.assertEqual(len(snapshot.navigation(2).components["area/00001.dnm"]["faces"]), 2)
            self.assertEqual(snapshot.scenes[2].summary()["navigation"]["status"], "loaded")

    def test_payload_config_and_scene_cache_after_close(self):
        with tempfile.TemporaryDirectory() as temp:
            payload = Path(temp)
            config = payload / DEFAULT_ENTRY
            config.parent.mkdir(parents=True)
            config.write_bytes(b"ServerSet {\nszResPath=/opt/xxserver/other/world\n}\n")
            files = fixture()
            for name, value in files.items():
                path = payload / "other/world" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value.encode("gb18030"))
            mount, settings = open_configured_world(payload, ("mb", "dynamicmb", "script", "scn"))
            self.assertEqual(settings["world_root_in_payload"], "other/world")
            with mount as resources:
                snapshot = WorldSnapshot.load(resources, preload=True, main_ids=[], dynamic_ids=[])
            self.assertEqual(snapshot.scenes[12].missing, {"height": "missing_component"})
            self.assertEqual(snapshot.scenes[13].missing, {"height": "missing_directory", "mark": "missing_directory"})
            first = snapshot.query(12, 8, "npc", 1)
            self.assertEqual(first, snapshot.query(12, 8, "npc", 1))
            self.assertEqual(first["records"][0]["markers"][0]["position"], [1, 2, 3])
            self.assertEqual(first["source_files"]["marks"]["sha256"],
                             hashlib.sha256(files["resource/scn/first/mark.xml"].encode()).hexdigest())
            self.assertEqual(first["source_files"]["refresh"]["origin"], "mb/server/area_refresh/district.txt")

    def test_zipapp_boot_keeps_healthy_scene_and_queries_after_invalid_mark(self):
        from test_scene_catalog import HEIGHT
        from test_scene_resources import mesh_fixture

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = root / "world.pyz"
            build(app)
            files = fixture()
            files["mb/scenes.txt"] += "broken\t14\tunused\t1\n"
            files["resource/scn/broken/mark.xml"] = "<unterminated>"
            for name, value in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value.encode("gb18030"))
            for directory in ("broken", "first"):
                nav = root / "resource/scn" / directory / "area"
                nav.mkdir()
                (nav / "height.float").write_bytes(HEIGHT)
                (nav / "recttree.drt").write_bytes(b"drt" + struct.pack("<QHHHBB", 1 << 63, 0, 0, 4096, 2, 0))
                (nav / "sitelist.txt").write_bytes(b"00001 pos[1,2]\n-1 1\n")
                (nav / "relation.dar").write_bytes(b"dar")
                (nav / "00001.dnm").write_bytes(mesh_fixture(reverse=0))
            command = [sys.executable, "-I", "-S", "-B", str(app), temp]
            for content, reason in (("<unterminated>", "invalid_component"), ("<Root/>", "invalid_mark_layout")):
                (root / "resource/scn/broken/mark.xml").write_text(content, encoding="ascii")
                run = subprocess.run([*command, "boot", "--scene-id", "14", "--scene-id", "12",
                                      "--point", "14", "position", "0", "--point", "12", "position", "0"],
                                     capture_output=True, cwd=temp)
                self.assertEqual(run.returncode, 1, run.stderr.decode("utf-8", errors="replace"))
                result = json.loads(run.stdout)
                invalid = result["scenes"]["14"]["component_errors"]["mark"]
                self.assertEqual((invalid["path"], invalid["reason"]), ("mark.xml", reason))
                self.assertNotIn("mark", result["scenes"]["14"]["missing"])
                self.assertIn("broken/mark.xml", result["points"][0]["detail"])
                self.assertEqual(result["points"][1]["count"], 1)
                self.assertEqual(result["points"][1]["point"]["position"], [1, 2, 3])
                single = subprocess.run([*command, "scene", "--id", "14", "--at-mark", "position", "0"],
                                        capture_output=True, cwd=temp)
                self.assertEqual(single.returncode, 2)
                self.assertIn(b"broken/mark.xml", single.stderr)
                queries = (b'{"op":"actor.create","identity":"test-only"}\n'
                           b'{"op":"marker","scene_id":12,"alias":"position","index":0}\n'
                           b'{"op":"shutdown"}\n')
                resident = subprocess.run([*command, "serve-scenes", "--scene-id", "14", "--scene-id", "12"],
                                          input=queries, capture_output=True, cwd=temp, timeout=20)
                self.assertEqual(resident.returncode, 0, resident.stderr.decode("utf-8", errors="replace"))
                startup, disabled, answer, stopped = map(json.loads, resident.stdout.splitlines())
                self.assertEqual(startup["state"], "degraded")
                self.assertEqual(startup["scenes"]["14"]["component_errors"]["mark"]["reason"], reason)
                self.assertEqual(startup["scenes"]["12"]["state"], "ready")
                self.assertEqual(disabled["error"], "synthetic_actors_disabled")
                self.assertEqual(answer["result"]["point"]["position"], [1, 2, 3])
                self.assertEqual(stopped["result"]["state"], "stopped")

            for case, compile_status, slot, calls in (
                ("enabled", "compiled", 0, 1),
                ("syntax_error", "syntax_error", -1, 0),
                ("missing_declaration", "compiled", -1, 0),
                ("arity_mismatch", "compiled", -1, 0),
                ("disabled", "compiled", -1, 0),
                ("lookup_only", "compiled", None, 0),
            ):
                with self.subTest(case=case):
                    args = [*command, "serve-scenes", "--scene-id", "12", "--startup-callback-fixture", case]
                    process = subprocess.run(args, input=b'{"op":"status"}\n{"op":"shutdown"}\n',
                                             capture_output=True, cwd=temp, timeout=20)
                    self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
                    startup, status, stopped = map(json.loads, process.stdout.splitlines())
                    self.assertEqual(startup["state"], "ready")
                    probe = startup["startup_callback_fixture"]
                    evidence = probe["diagnostics"]
                    self.assertEqual(evidence["compilation"]["status"], compile_status)
                    self.assertEqual(evidence["slot_read"]["value"], slot)
                    self.assertEqual(evidence["callback"]["call_count"], calls)
                    self.assertEqual(status["result"]["startup_callback_fixture"], probe)
                    self.assertEqual(stopped["result"]["state"], "stopped")
            failed = subprocess.run([*command, "serve-scenes", "--scene-id", "14",
                                     "--startup-callback-fixture", "enabled"], input=b"", capture_output=True,
                                    cwd=temp, timeout=20)
            self.assertEqual(failed.returncode, 1, failed.stderr.decode("utf-8", errors="replace"))
            self.assertEqual(json.loads(failed.stdout)["startup_callback_fixture"]["state"], "skipped_no_ready_scene")

            from resident_scene_service import run

            response = io.StringIO()
            requests = io.StringIO('{"op":"marker","scene_id":12,"alias":"position","index":0}\n{"op":"shutdown"}\n')
            with patch("compiled_callback.run_fixture", side_effect=RuntimeError("test probe failed")):
                self.assertEqual(run(root, (12,), requests, response, startup_callback_fixture="enabled"), 0)
            startup, marker, stopped = map(json.loads, response.getvalue().splitlines())
            self.assertEqual(startup["state"], "ready")
            self.assertEqual(startup["startup_callback_fixture"], {
                "case": "enabled", "phase": "after_scene_initialization", "state": "probe_failed",
                "error": "RuntimeError", "detail": "test probe failed",
            })
            self.assertEqual(marker["result"]["point"]["position"], [1, 2, 3])
            self.assertEqual(stopped["result"]["state"], "stopped")

    def test_packaged_gateway_imports_without_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / "world.pyz"
            build(app)
            # The boot CLI loads the gateway lazily, so boot alone misses absent combat modules.
            subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                            "import sys; sys.path.insert(0, sys.argv[1]); import native_gateway_server, trial_combat",
                            str(app)], cwd=temp, check=True, timeout=30)

    def test_source_zipapp_uses_configured_archive_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app, second = root / "world.pyz", root / "again.pyz"
            self.assertEqual(build(app), build(second))
            self.assertEqual(app.read_bytes(), second.read_bytes())
            with ZipFile(app) as archive:
                self.assertTrue(all(name.endswith(".py") for name in archive.namelist()))
            bundle = root / "snapshot.tar.gz"
            values = {DEFAULT_ENTRY: "ServerSet {\nszResPath=/opt/xxserver/alt\n}\n",
                      TRADE_ENTRY: "ServerSet {\nszResPath=/opt/xxserver/trade\nszCharSet=ASCII\n}\n"}
            values.update({"alt/" + key: val for key, val in fixture().items()})
            values.update({"trade/" + key: val for key, val in fixture().items()})
            values["trade/mb/etc/goodchar.txt"] = "ABC"
            with tarfile.open(bundle, "w:gz") as archive:
                for name, value in values.items():
                    raw = value.encode("gb18030")
                    info = tarfile.TarInfo(PAYLOAD + name)
                    info.size = len(raw)
                    archive.addfile(info, io.BytesIO(raw))
                terrain = bytearray(struct.pack("<I", 100))
                for x in range(16):
                    for z in range(16):
                        first_tile = (x, z) == (0, 0)
                        terrain.extend(struct.pack("<III", x, z, 65536 if first_tile else 0))
                        if first_tile:
                            terrain.extend(struct.pack("<65536f", *range(65536)))
                info = tarfile.TarInfo(PAYLOAD + "runtime/xx/shm/TTYGZS/resource/scn/first/area/height.float")
                info.size = len(terrain)
                archive.addfile(info, io.BytesIO(terrain))
                for path in ("mb/index_list.txt", "mb/scenes.txt", "resource/scn/first/mark.xml"):
                    raw = fixture()[path].encode("gb18030")
                    info = tarfile.TarInfo(PAYLOAD + "runtime/xx/shm/TTYGZS/" + path)
                    info.size = len(raw)
                    archive.addfile(info, io.BytesIO(raw))
            run = subprocess.run([sys.executable, "-I", "-S", "-B", str(app), str(bundle), "boot",
                                  "--from-config", "--preload-scenes", "--query", "12", "8", "npc", "1",
                                  "--point", "12", "position", "0", "--point", "12", "position", "1"],
                                 capture_output=True, cwd=temp)
            self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", errors="replace"))
            report = json.loads(run.stdout)
            self.assertEqual(report["configuration"]["world_root_in_payload"], "alt")
            self.assertEqual(report["startup_characters"]["status"], "missing")
            self.assertEqual(report["queries"][0]["records"][0]["marker_alias"], "position")
            self.assertEqual(report["scenes"]["13"]["available_files"], 0)
            first, beyond = report["points"]
            self.assertEqual(first["point"]["position"], [1, 2, 3])
            self.assertEqual((beyond["count"], beyond["point"]), (1, None))
            command = [sys.executable, "-I", "-S", "-B", str(app), str(bundle)]
            trade = subprocess.run([*command, "boot", "--from-config", "--service", "trade",
                                    "--query", "12", "8", "npc", "1"], capture_output=True, cwd=temp)
            self.assertEqual(trade.returncode, 0, trade.stderr.decode("utf-8", errors="replace"))
            report = json.loads(trade.stdout)
            self.assertEqual(report["configuration"]["entry"], TRADE_ENTRY)
            self.assertEqual(report["configuration"]["world_root_in_payload"], "trade")
            self.assertEqual(report["configuration"]["character_encoding_setting"]["line"], 3)
            self.assertEqual((report["startup_characters"]["encoding"], report["startup_characters"]["characters"]),
                             ("ASCII", 3))
            self.assertEqual(report["queries"][0]["records"][0]["marker_alias"], "position")
            invalid = subprocess.run([*command, "boot", "--service", "trade"], capture_output=True, cwd=temp)
            self.assertEqual(invalid.returncode, 2)
            self.assertIn(b"boot --service requires --from-config", invalid.stderr)
            mark = subprocess.run([*command, "scene", "--id", "12", "--at-mark", "position", "0"],
                                  capture_output=True, cwd=temp)
            self.assertEqual(mark.returncode, 0, mark.stderr.decode("utf-8", errors="replace"))
            report = json.loads(mark.stdout)
            self.assertEqual(report["point"]["position"], [1, 2, 3])
            self.assertEqual((report["height"], report["method"]), (259, "integer_sample"))
            self.assertEqual(set(report["sources"]), {"first/mark.xml", "first/area/height.float"})
            ground = subprocess.run([*command, "scene", "--id", "12", "--height-at", "1.5", "3.25"],
                                    capture_output=True, cwd=temp)
            self.assertEqual(ground.returncode, 0, ground.stderr.decode("utf-8", errors="replace"))
            report = json.loads(ground.stdout)
            self.assertEqual((report["height"], report["method"]), (387.25, "bilinear"))
            self.assertEqual(set(report["sources"]), {"first/area/height.float"})
            absent = subprocess.run([*command, "scene", "--id", "12", "--at-mark", "position", "1"],
                                    capture_output=True, cwd=temp)
            self.assertEqual(absent.returncode, 2)
            self.assertIn(b"ordinal 1 outside group of 1", absent.stderr)


if __name__ == "__main__":
    unittest.main()
