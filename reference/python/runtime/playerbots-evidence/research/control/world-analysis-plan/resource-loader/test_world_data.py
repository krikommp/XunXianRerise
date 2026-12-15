import hashlib
import tempfile
import unittest
from pathlib import Path

from load_world_resources import verify
from resource_mount import WorldResources
from world_data import WorldData, load_scene


class WorldDataTests(unittest.TestCase):
    def test_refresh_templates_keep_table_namespace_and_candidate_order(self):
        from area_query import add_refresh_templates
        from test_scene_catalog import FixtureResources
        from world_data import TableSet

        resources = FixtureResources("")
        resources.files.update({
            ("mb", "index_list.txt"): (b"header\nNPC\t82\tnpc\t1\t1\t0\t1*0\nStill\t87\tstill\t1\t1\t0\t1*0\n"
                                       b"Picture\t83\tpicture\t1\t1\t0\t1*0\n"),
            ("mb", "npc.txt"): b"header\nNPC\t6110\t12\t21\t1\t3585\nOther\t4002\t1\t0\t0\t3585\nMissing\t4003\t1\t0\t0\t7777\n",
            ("mb", "picture.txt"): b"header\nPicture\t3585\tmodel.cct\t\t1.25\n",
            ("mb", "still.txt"): b"header\nStill\t6110\t3\t779\t4\t1001\t1\n",
        })
        main = TableSet.load(resources, "mb", (82, 87, 83))
        resources.reads.clear()

        def query(kind, fields):
            result = {"refresh_kind": kind, "records": [{"raw_fields": fields}]}
            return add_refresh_templates(result, main)["records"][0]["templates"]

        npc = query("npc", ["1", "", "6110*4001*bad*6110"])
        self.assertEqual([row["status"] for row in npc["candidates"]],
                         ["found", "row_missing", "invalid_reference", "found"])
        self.assertEqual([row["id"] for row in npc["candidates"]], [6110, 4001, None, 6110])
        self.assertEqual(npc["candidates"][0]["definition"]["fields"]["name"]["raw"], "NPC")
        chain = query("npc", ["1", "", "4002*6110*4003"])["candidates"]
        self.assertEqual([row["id"] for row in chain], [4002, 6110, 4003])
        self.assertEqual([row["appearance"]["status"] for row in chain], ["found", "found", "row_missing"])
        self.assertEqual([row["appearance"]["id"] for row in chain], [3585, 3585, 7777])
        self.assertEqual(chain[0]["appearance"]["definition"]["fields"]["model_config"]["raw"], "model.cct")
        still = query("still", ["1", "", "6110"])
        self.assertEqual(still["candidates"][0]["definition"]["fields"]["name"]["raw"], "Still")
        self.assertNotIn("appearance", still["candidates"][0])
        self.assertEqual(query("still", ["1"])["status"], "column_missing")
        self.assertEqual(query("still", ["1", "", ""])["status"], "empty_reference")
        self.assertEqual(resources.reads, [])

    def test_still_attributes_distinguish_zero_missing_and_unavailable(self):
        from area_query import add_refresh_templates
        from test_scene_catalog import FixtureResources
        from world_data import TableSet

        resources = FixtureResources("")
        resources.files.update({
            ("mb", "index_list.txt"): (b"header\nStill\t87\tstill\t1\t1\t0\t1*0\n"
                                       b"Attributes\t86\tattributes\t1\t1\t0\t1*0*2*4\n"),
            ("mb", "still.txt"): (b"header\nRegular\t4001\t3\nZero\t4002\t0\nMissing\t4003\t8\n"
                                  b"Malformed\t4004\t4\nBlankID\t4005\t\nBlankSize\t4006\t5\n"),
            ("mb", "attributes.txt"): (b"header\nRegular\t3\t0.5\t\nZero\t0\t0\t\nInvalid\t4\tbad\t\n"
                                       b"Empty\t5\t\t\n"),
        })
        main = TableSet.load(resources, "mb", (87, 86))
        without_attributes = TableSet.load(resources, "mb", (87,))
        resources.reads.clear()

        def query(tables):
            result = {"refresh_kind": "still", "records": [{"raw_fields": ["1", "", "4001*4002*4003*4004*4005*4006"]}]}
            return add_refresh_templates(result, tables)["records"][0]["templates"]["candidates"]

        candidates = query(main)
        self.assertEqual([row["status"] for row in candidates], ["found"] * 6)
        self.assertEqual([row["attributes"]["id"] for row in candidates], [3, 0, 8, 4, 0, 5])
        self.assertEqual([row["attributes"]["footprint"] for row in candidates], [
            {"status": "from_attribute", "value": 0.5},
            {"status": "from_attribute", "value": 0.0},
            {"status": "missing_row_default", "value": 0.0},
            {"status": "invalid_field", "value": None},
            {"status": "from_attribute", "value": 0.0},
            {"status": "empty_field_default", "value": 0.0},
        ])
        self.assertEqual(candidates[4]["attributes"]["raw"], "")
        self.assertEqual(candidates[4]["attributes"]["conversion"], "empty_to_zero")
        unavailable = query(without_attributes)[0]["attributes"]
        self.assertEqual(unavailable["status"], "table_unavailable")
        self.assertEqual(unavailable["footprint"], {"status": "unverified", "value": None})
        self.assertEqual(resources.reads, [])

    def test_event_script_references_keep_raw_values_and_ambiguous_sources(self):
        from test_scene_catalog import FixtureResources
        from world_event_scripts import world_event_script_report

        resources = FixtureResources("")
        scripts = [
            ("**id", "perm", "module", *([""] * 34),
             "int WorldEvent_Beg(int)", "void WorldEvent_Step(int)", "void WorldEvent_End(int)",
             "void WorldEvent_Join(int,int,int)"),
            ("", "", "iPlayerID位置", *([""] * 34), "0", "0", "0", "1"),
            ("0", "0", "zero", *([""] * 34), "0", "1", "0", "0"),
            ("3", "0", "exact", *([""] * 37), "0"),
            ("1", "0", "Exact", *([""] * 37), "1"),
            ("2", "0", "unknown", *([""] * 37), "1"),
        ]
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nRegistry\t149\tscripts\t0\t0\t1\t0*3\n",
            ("mb", "scripts.txt"): ("\n".join("\t".join(row) for row in scripts) + "\n").encode("gb18030"),
            ("dynamicmb", "index_list.txt"): b"header\nEvents\t3\tevents\t1\t1\t0\t1*0\n",
            ("script", "one/Exact.c"): b"void Example() {}\n",
            ("script", "two/Exact.c"): b"void Example() {}\n",
            ("script", "three/Unknown.c"): b"void Example() {}\n",
        })

        def row(event_id, script, event_type="3", params=""):
            return "\t".join(("event", str(event_id), "", event_type, *([""] * 11), params, script))

        events = [row(event_id, script) for event_id, script in enumerate(("", "0", "001", "2", "8", "bad"), 1)]
        events.extend([row(8, "", params="0*9"), row(9, "", params="001*700"),
                       row(10, "", "6", "not-a-script"), row(11, "", params="*1"),
                       row(12, "", params=""), row(13, "", "broken", "1")])
        resources.files["dynamicmb", "events.txt"] = ("header\n" + "\n".join(events) + "\n").encode("ascii")
        world = WorldData.load(resources, (149,), (3,))
        resources.reads.clear()
        report = world_event_script_report(world, (1, 2, 3, 4, 5, 6, 7))
        self.assertEqual([event["status"] for event in report["events"]],
                         ["empty_reference", "zero_reference", "source_ambiguous", "source_missing",
                          "registration_missing", "invalid_reference", "event_missing"])
        found = report["events"][2]
        self.assertEqual(found["event"]["raw"], "001")
        self.assertEqual(found["registration_id"], 1)
        self.assertEqual([source["path"] for source in found["sources"]], ["one/Exact.c", "two/Exact.c"])
        self.assertEqual(found["callback"]["selected_registration"], 3)
        self.assertEqual(found["callback"]["state"], "disabled")
        stepped = world_event_script_report(world, range(8, 14), phase="step")["events"]
        self.assertEqual([event["status"] for event in stepped],
                         ["source_missing", "source_ambiguous", "event_type_not_applicable",
                          "invalid_reference", "empty_reference", "invalid_event_type"])
        self.assertEqual(stepped[0]["registration_id"], 0)
        self.assertEqual(stepped[0]["registration"]["module"], "zero")
        self.assertEqual(stepped[0]["callback"]["slot"], 35)
        self.assertEqual(stepped[1]["event"]["raw"], "001*700")
        self.assertEqual(stepped[1]["registration_id"], 1)
        for phase, slot in (("begin", 34), ("end", 36)):
            with self.subTest(phase=phase):
                event = world_event_script_report(world, (8,), phase=phase)["events"][0]
                self.assertEqual((event["registration_id"], event["callback"]["slot"]), (0, slot))
                self.assertEqual(event["callback"]["state"], "disabled")
        self.assertEqual(resources.reads, [])

    def test_event_participation_keeps_raw_values_and_matches_its_description_key(self):
        from test_scene_catalog import FixtureResources
        from world_event_scripts import world_event_script_report

        resources = FixtureResources("")
        activities = [
            ("", "0", "", "", "", "", "", "1"),
            ("", "20", "", "", "", "", "", ""),
            ("", "21", "", "", "", "", "", "1"),
            ("", "22", "", "", "", "", "", "0"),
            ("", "23", "", "", "", "", "", "3"),
            ("", "24", "", "", "", "", "", " invalid "),
            ("", "25"),
            ("", "26", "", "", "", "", "", "1"),
            ("", "26", "", "", "", "", "", "0"),
            ("", "28", "", "", "", "", "", " 1trail "),
            ("", "65557", "", "", "", "", "", "0"),
            ("", "-1", "", "", "", "", "", "0"),
        ]
        inputs = ("", "0", "20", "21", "22", "23", "24", "25", "26", "27", "bad")
        events = [("event", str(key), *([""] * 15), raw) for key, raw in enumerate(inputs, 1)]
        events.append(("event", "12"))
        events.append(("event", "13", *([""] * 15), "28"))
        events.extend([("event", "14", *([""] * 15), "65557"),
                       ("event", "15", *([""] * 15), "-1")])
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nActivities\t415\tactivities\t1\t1\t0\t1*0*1*1*1*1*1*0\n",
            ("mb", "activities.txt"): ("header\n" + "\n".join("\t".join(row) for row in activities)).encode("ascii"),
            ("dynamicmb", "index_list.txt"): b"header\nEvents\t3\tevents\t1\t1\t0\t1*0\n",
            ("dynamicmb", "events.txt"): ("header\n" + "\n".join("\t".join(row) for row in events)).encode("ascii"),
        })
        world = WorldData.load(resources, (415,), (3,))
        resources.reads.clear()
        rows = world_event_script_report(world)["events"]
        self.assertEqual([row["participation"]["status"] for row in rows], [
            "description_zero", "description_zero", "notify", "script", "notify", "other_method",
            "notify", "method_column_missing", "activity_ambiguous", "activity_missing",
            "invalid_description_id", "description_column_missing", "script", "notify", "notify",
        ])
        self.assertIsNone(rows[1]["participation"]["method"])
        self.assertEqual(rows[2]["participation"]["method"]["raw"], "")
        self.assertEqual(rows[2]["participation"]["method"]["value"], 0)
        self.assertEqual(rows[6]["participation"]["method"]["raw"], " invalid ")
        self.assertEqual(rows[6]["participation"]["method"]["conversion"], "no_decimal_prefix")
        self.assertEqual(rows[12]["participation"]["method"]["conversion"], "decimal_prefix")
        self.assertEqual(rows[3]["status"], "empty_reference")
        self.assertNotIn("notification", rows[3]["participation"])
        self.assertEqual(rows[6]["participation"]["notification"]["activity_description_id_u16"], 24)
        self.assertEqual(rows[13]["participation"]["description"]["id"], 65557)
        self.assertEqual(rows[13]["participation"]["notification"]["activity_description_id_u16"], 21)
        self.assertEqual(rows[14]["participation"]["notification"]["activity_description_id_u16"], 65535)
        self.assertEqual(resources.reads, [])

    def test_method_units_use_a_separate_namespace_and_resolve_static_children(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] = (
            b"header\nU1\t199\tu1\t1\t1\t0\t3*0*4\nU2\t226\tu2\t1\t1\t0\t3*0*4\n"
            b"T1\t200\tt1\t0\t1\t0\t0*0*0*0*0\nM1\t182\tm1\t1\t1\t0\t0*0\n"
            b"MT\t183\tmt\t0\t1\t0\t0*0*0*0*0\n"
        )
        resources.files["mb", "m1.txt"] = b"header\n1\t14\t3*4*5\n"
        resources.files["mb", "mt.txt"] = b"header\n3\t2\t10002\t0\t20\n4\t2\t10002\t0\t-11598\n5\t2\t10002\t0\t-1\n"
        resources.files["mb", "u1.txt"] = b"header\nsource\t14\t3*4*5*6*0\n"
        resources.files["mb", "u2.txt"] = b"header\nchild\t20\t\n"
        resources.files["mb", "t1.txt"] = (b"header\n3\t2\t10002\t0\t0\n3\t2\t10002\t0\t20\n"
                                            b"4\t2\t10002\t0\t0\n5\t2\t10002\t0\t-11598\n6\t2\t30002\t0\t20\n")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        world = WorldData.load(resources)
        self.assertEqual(world.method_groups.methods[14].table_id, 182)
        result = world.method_units.query(14)
        self.assertEqual(result["source"]["table_id"], 199)
        self.assertEqual(result["triggers"][0]["child_unit"],
                         {"unit_id": 20, "status": "found", "source": {"table_id": 226, "path": "u2.txt", "line": 2}})
        self.assertEqual(result["triggers"][1]["child_unit"]["status"], "unit_tables_incomplete")
        self.assertEqual(result["triggers"][2]["child_unit"]["status"], "runtime_value")
        self.assertEqual(result["triggers"][2]["child_unit"]["runtime_key"], 1598)
        self.assertNotIn("child_unit", result["triggers"][3])
        self.assertEqual(result["triggers"][4]["status"], "missing_trigger")
        summary = world.method_units.summary()
        self.assertEqual((summary["units"], summary["child_references"], summary["resolved_child_references"]), (2, 3, 1))
        links = [link["child_unit"] for link in world.method_groups.query_method(14)["triggers"]]
        self.assertEqual([child["status"] for child in links], ["found", "runtime_value", "unit_tables_incomplete"])
        self.assertEqual(links[0], result["triggers"][0]["child_unit"])
        self.assertEqual(links[2]["unit_id"], -1)

    def test_pet_workshop_uses_exclusive_scan_and_last_small_index_row(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] = b"header\nWorkshop\t308\tworkshop\t1\t1\t0\t3*0\n"
        rows = [(4, "2"), (1, "1"), (2, ""), (1, "3"), (3, "2147483647"), (0, "-1")]
        resources.files["mb", "workshop.txt"] = ("header\n" + "".join(
            "\t".join(["work", str(key), *([""] * 16), count]) + "\n" for key, count in rows
        )).encode("ascii")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        index = WorldData.load(resources).pet_workshop
        result = index.summary()
        self.assertEqual((result["rows"], result["scan_upper_bound"], result["scanned_rows"], result["actor_entries"]),
                         (6, 4, 4, 3))
        self.assertEqual(tuple(index.actor_ordinals(1)), (1, 2, 3))
        self.assertEqual(index.query(1)["source"]["line"], 5)
        self.assertEqual(index.query(2)["actor_count_raw"], "")
        self.assertEqual(index.query(3)["actor_count"], 0)
        self.assertEqual(index.query(4)["status"], "outside_scan")
        self.assertEqual(index.query(5)["status"], "missing_row")

    def test_combat_catalog_keeps_local_method_ids_and_repeated_triggers(self):
        from types import SimpleNamespace
        from skill_catalog import SkillCatalog

        records = {}
        for table, trigger in ((196, "10001"), (214, "10006")):
            records[table] = {1: ("action", "1", "7*8")}
            records[table + 1] = {7: ("1", "7", "5"), 8: ("1", "8", "6*6")}
            records[table + 2] = {5: ("5", "0", trigger, "0", "5", "", "", "8", ""),
                                  6: ("6", "0", "10001", "8", "0", "4", "", "60")}

        def table_for(number):
            return SimpleNamespace(row=lambda key: SimpleNamespace(cells=records[number][key]))

        catalog = SkillCatalog(SimpleNamespace(table=table_for))
        npc, mount = catalog[196, 1], catalog[214, 1]
        self.assertIs(catalog[196, 1], npc)
        self.assertNotEqual(npc.methods, mount.methods)
        self.assertEqual(len(mount.methods[1].triggers(10001)), 2)
        self.assertIsNone(mount.status_jump(0, set()))
        self.assertEqual(mount.status_jump(0, {1}), 1)
        with self.assertRaises(ValueError):
            npc.status_jump(0, {1})
        with self.assertRaises(ValueError):
            mount.methods[1].direct_hit()
        with self.assertRaises(ValueError):
            mount.slot(99)
        with self.assertRaises(ValueError):
            catalog[197, 1]
        with self.assertRaises(KeyError):
            catalog[214, 77]

    def test_method_groups_keep_first_registrations_in_family_order(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("")
        resources.files["mb", "index_list.txt"] = (
            b"header\nG2\t184\tg2\t1\t1\t0\t3*0*4\nM2\t185\tm2\t1\t1\t0\t0*0\n"
            b"G1\t181\tg1\t1\t1\t0\t3*0*4\nM1\t182\tm1\t1\t1\t0\t0*0\n"
            b"T1\t183\tt1\t0\t1\t0\t0\n"
        )
        resources.files["mb", "g1.txt"] = b"header\nfirst\t1\t100*100*900\nempty\t2\t\n"
        resources.files["mb", "g2.txt"] = b"header\nsecond\t1\t200\nother\t4\t200\n"
        resources.files["mb", "m1.txt"] = b"header\n1\t100\t3*9*4*3\n"
        resources.files["mb", "m2.txt"] = b"header\n2\t100\n2\t200\t3\n"
        resources.files["mb", "t1.txt"] = b"header\n3\t256\t10001\n4\t0\t30001\n"
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        world = WorldData.load(resources)
        index = world.method_groups
        self.assertEqual(index.groups[1].method_ids, (100, 100, 900))
        self.assertEqual(index.query(1, 1)["method"], {"table_id": 182, "path": "m1.txt", "line": 2})
        triggers = index.query(1, 1)["triggers"]
        self.assertEqual([(link["trigger_id"], link["status"]) for link in triggers],
                         [(3, "found"), (9, "missing_trigger"), (4, "found"), (3, "found")])
        self.assertEqual(triggers[0]["source"], {"table_id": 183, "path": "t1.txt", "line": 2})
        self.assertEqual([link["startup_admitted"] for link in triggers], [True, None, False, True])
        self.assertEqual([entry.trigger_id for entry in index.startup_events(100)[0]], [3, 3])
        self.assertEqual(index.query(4, 0)["triggers"][0]["status"], "table_unavailable")
        self.assertEqual(index.resolve(1, 0), index.resolve(1, 1))
        self.assertIsNone(index.resolve(1, -1))
        self.assertEqual(index.query(1, 2)["status"], "missing_method")
        self.assertEqual(index.query(2, 0)["status"], "ordinal_out_of_range")
        self.assertEqual(index.query(3, 0)["status"], "missing_group")
        result = index.summary()
        self.assertEqual((result["status"], result["groups"], result["methods"], result["unresolved_references"]),
                         ("partial", 3, 2, 1))
        self.assertEqual((result["trigger_references"], result["unresolved_trigger_references"],
                          result["startup_admitted_triggers"]), (5, 2, 2))
        self.assertEqual(result["group_sources"]["duplicate_rows"], 1)
        self.assertEqual(result["method_sources"]["duplicate_rows"], 1)

    def test_scene_areas_derive_in_area_order_and_keep_unmatched_scene_lists(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("")
        area_types = "*".join(["3", "0", "3"] + ["0"] * 13 + ["4"])
        resources.files["mb", "index_list.txt"] = (
            f"header\nscenes\t123\tscenes\t1\t1\t0\t3*0*4*0\n"
            f"areas\t121\tareas\t1\t1\t0\t{area_types}\n".encode("ascii")
        )
        resources.files["mb", "scenes.txt"] = (
            b"header\ncopy\t1\t55\t1\ncopy\t2\t\t33\nother\t3\t7*99*7\t32\nempty\t4\t\t32\n"
        )
        area_rows = [("start", "8", "one", "2*1*1"),
                     ("dup", "7", "old", "1"), ("dup", "7", "new", "1")]
        resources.files["mb", "areas.txt"] = ("header\n" + "".join(
            "\t".join([name, area_id, alias, *([""] * 13), owners]) + "\n"
            for name, area_id, alias, owners in area_rows
        )).encode("ascii")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        world = WorldData.load(resources)
        index = world.scene_areas
        self.assertEqual(world.main.manager.raw(123, 1, 2), "55")
        self.assertEqual(index.scenes[1].original_ids, (55,))
        self.assertEqual(index.scenes[1].effective_ids, (8, 7, 7))
        self.assertEqual(index.scenes[2].effective_ids, (8,))
        self.assertEqual(index.scenes[3].effective_ids, (7, 99, 7))
        self.assertEqual(index.scenes[3].missing, (99,))
        self.assertEqual([row.cells[2] for _, row in index.scenes[3].registered], ["new", "new"])
        self.assertEqual(index.scenes[4].effective_ids, ())
        self.assertEqual((index.summary()["derived_scenes"], index.summary()["changed_scenes"]), (2, 2))

    def test_item_category_uses_ordered_rows_and_keeps_explicit_zero(self):
        from test_scene_catalog import FixtureResources

        resources = FixtureResources("map\t1\t\t1\n")
        resources.files["dynamicmb", "index_list.txt"] = b"header\n"
        resources.files["mb", "index_list.txt"] += b"Items\t41\titem/a*item/b*item/c\t0\t1\t0\t0*1*0*0\n"
        header = b"id\tname\ttype\tcategory\n"
        resources.files["mb", "item/a.txt"] = (header + b"7\ta\t44\t121\n8\tb\t44\t\n"
                                             b"9\tc\t44\t0\n10\td\t44\tbad\n")
        resources.files["mb", "item/c.txt"] = header + b"7\te\t11\t121\n"
        world = WorldData.load(resources)
        index = world.item_categories
        self.assertEqual(index.summary(), {"status": "partial", "table_id": 41, "category_column": 3,
                                           "rows": 5, "categories": 2, "indexed_rows": 3,
                                           "skipped_empty": 1, "skipped_invalid": 1,
                                           "missing_members": ("item/b.txt",)})
        candidates = index.candidates(121)
        self.assertEqual([(item.item_id, item.row.path, item.row.line) for item in candidates],
                         [(7, "item/c.txt", 2), (7, "item/a.txt", 2)])
        self.assertEqual([item.item_id for item in index.candidates(0)], [9])
        self.assertEqual(index.candidates(44), ())
        self.assertEqual(index.candidates(999), ())
        self.assertIsNone(WorldData.load(resources, main_ids=[123]).item_categories)
        for path in ("item/a.txt", "item/b.txt", "item/c.txt"):
            resources.files["mb", path] = header
        empty = WorldData.load(resources).item_categories
        self.assertEqual((empty.summary()["status"], empty.summary()["rows"]), ("loaded", 0))
        self.assertEqual(empty.candidates(0), ())

    def test_resident_data_and_separate_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "mb/index_list.txt": "header\nrows\t1\trows\t0\t1\t0\t0*3\n"
                                     "client\t2\tclient_only\t0\t1\t2\t0\n",
                "mb/rows.txt": "key\tname\n1\tmain\n",
                "dynamicmb/index_list.txt": "header\nrows\t1\trows\t0\t1\t0\t0*3\n",
                "dynamicmb/rows.txt": "key\tname\n1\tdynamic\n",
                "script/test.c": '#include "header.h"\n',
                "script/header.h": "// declarations\n",
                "mb/server/area_refresh/test.txt": "刷新ID\t脚本别名\t角色ID\t最小刷新时间\t最大刷新时间\t玩家影响\t数量\t基准入口点\n"
                                                    "3\tspot\t5\n3\tspot2\t6\n",
                "resource/scn/test/area.xml": "<areas><area id='7'/></areas>",
            }
            for name, content in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content.encode("gb18030"))
            with WorldResources(root) as resources:
                world = WorldData.load(resources)
                scene = load_scene(resources, "test/area.xml")
            self.assertFalse(world.errors)
            self.assertFalse(world.main.errors)
            self.assertFalse(world.dynamic.errors)
            self.assertEqual(world.main.skipped, {2: 2})
            self.assertEqual(world.main.manager.raw(1, 1, 1), "main")
            self.assertEqual(world.dynamic.manager.raw(1, 1, 1), "dynamic")
            rows = world.refresh["server/area_refresh/test.txt"].by_id[3]
            self.assertEqual([row.cells[2] for row in rows], ["5", "6"])
            self.assertEqual(world.scripts["test.c"].includes[0].candidate, "header.h")
            self.assertEqual(world.unresolved_includes, [])
            self.assertEqual(scene.find("area").get("id"), "7")

    def test_missing_index_and_unknown_id_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mb").mkdir()
            (Path(tmp) / "mb/index_list.txt").write_bytes(b"header\n")
            with WorldResources(tmp) as resources:
                world = WorldData.load(resources, main_ids=[5])
            self.assertEqual(world.main.errors, {5: "unregistered"})
            self.assertIn("index_list.txt", world.dynamic.errors)

    def test_absent_registered_member_leaves_a_queryable_empty_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mb").mkdir()
            (root / "dynamicmb").mkdir()
            (root / "dynamicmb/index_list.txt").write_bytes(b"header\n")
            (root / "mb/index_list.txt").write_bytes(b"header\nmissing\t42\tabsent\t0\t1\t1\t0\n")
            with WorldResources(root) as resources:
                world = WorldData.load(resources)
            self.assertEqual(world.main.manager.table(42).records, ())
            self.assertEqual(world.main.missing_members, {42: ["absent.txt"]})
            self.assertEqual(world.main.summary()["loaded_from_files"], 0)
            self.assertFalse(world.main.errors)
            with self.assertRaises(KeyError):
                world.main.manager.raw(42, 1, 0)

    def test_a_matching_digest_is_distinct_from_a_successful_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "resource/scn/test"
            base.mkdir(parents=True)
            malformed = b"<areas>"
            (base / "broken.xml").write_bytes(malformed)
            (base / "site.xml").write_bytes(b"<sites/>")
            expected = {"scn": {"test/missing.xml": "", "test/site.xml": "stale",
                                "test/broken.xml": hashlib.sha256(malformed).hexdigest()}}
            with WorldResources(tmp, "scn") as resources:
                report = verify(resources, ["scn"], expected)["scn"]
            self.assertEqual(report["files_read_and_hashed"], 2)
            self.assertEqual(report["uncompressed_bytes"], len(malformed) + len(b"<sites/>"))
            self.assertEqual(report["catalog_hash_matches"], 1)
            self.assertEqual(report["parse_status"], {"parsed": 1})
            self.assertCountEqual([issue["path"] for issue in report["issues"]], expected["scn"])


if __name__ == "__main__":
    unittest.main()
