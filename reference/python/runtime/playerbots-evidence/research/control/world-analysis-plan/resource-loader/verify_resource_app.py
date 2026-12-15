"""Build twice and exercise the distributed CLI in a temporary, data-only installation."""

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
from queue import Queue
import runpy
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread
from time import monotonic
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
CATALOG = HERE.parent.parent / "server-resource-catalog/archive-resources.tsv"
INTERLOCUTION_REFERENCE = CATALOG.parent / "interlocution-startup-reference/secondary-resources/reference.json"
INTERLOCUTION_YEAR = 2026
WEATHER_REFERENCE = CATALOG.parent / "startup-projection-reference/reference.json"
CONSUMER_REFERENCE = WEATHER_REFERENCE.parent / "consumer-projections/reference.json"
BUILDER = HERE / "build_resource_app.py"
WORLD = "home/xxserver-snapshot/payload/runtime/xx/shm/TTYGZS/"
COUNTS = {"packs": 2, "mb": 13, "dynamicmb": 68, "script": 2, "scn": 18985}
SCENE_EXTENSIONS = {".xml", ".byte", ".dword", ".dnm", ".bits", ".txt", ".drt", ".dar", ".float", ".rcu"}
STARTUP = {
    1: (1, 2, 4, 9, 11, 13, 16, 17, 18, 19, 186, 187, 352, 388, 481, 504, 544),
    33: (71, 72, 167, 174, 177, 189, 311, 371, 460, 549),
}
ABSENT_TABLE_FILES = {"1496": ["pet/pet_spirit5.txt"],
                      "1662": ["server/script_excel/chongziduikang/chongzi_team.txt"]}
REFRESH_DIGESTS = {"npc": "04ef6cc206bff2639d4853380883def4dce751509e81e77e2e98414810dd9f24",
                   "still": "bc52a9136ed0d2ac4217769803103fa57ac3d8b23d48a096b056c8e42b596a7d"}
MARK_DIGEST = "6a961537224d0b82d4f16cdd8e4746c7bd76063a2eadf97423076a4fe26577e9"
ISOLATED_PYTHON = [sys.executable, "-I", "-S", "-B"]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def data_group(path):
    if path in ("mb.dpk", "script.dpk"):
        return "packs"
    parts = PurePosixPath(path).parts
    suffix = PurePosixPath(path).suffix
    if parts[0] in ("mb", "dynamicmb") and suffix == ".txt":
        return parts[0]
    if parts[0] == "script" and suffix in (".h", ".c"):
        return "script"
    if parts[:2] == ("resource", "scn") and suffix in SCENE_EXTENSIONS:
        return "scn"
    return None


def make_data_archive(original, destination):
    expected, groups = {}, Counter()
    with CATALOG.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.reader(source, delimiter="\t")
        next(rows)
        for path, size, sha, *_ in rows:
            group = data_group(path)
            if group:
                check(path not in expected, f"duplicate frozen path {path}")
                expected[path] = (int(size), sha)
                groups[group] += 1
    check(groups == COUNTS, f"unexpected frozen archive membership: {groups}")
    seen, total_bytes = set(), 0
    with tarfile.open(original, "r|gz") as src, tarfile.open(destination, "w:gz", compresslevel=1) as dst:
        for member in src:
            if not member.name.startswith(WORLD):
                continue
            path = member.name[len(WORLD):]
            if path not in expected:
                continue
            length, digest = expected[path]
            check(path not in seen and member.isfile() and member.size == length, f"invalid member {path}")
            with src.extractfile(member) as data:
                payload = data.read()
            check(hashlib.sha256(payload).hexdigest() == digest, f"catalog SHA-256 mismatch: {path}")
            info = tarfile.TarInfo(WORLD + path)
            info.size = length
            dst.addfile(info, io.BytesIO(payload))
            total_bytes += length
            seen.add(path)
    check(seen == expected.keys(), f"missing data members: {sorted(expected.keys() - seen)[:10]}")
    return {"files": dict(groups), "total_files": len(seen), "source_bytes": total_bytes}


def build_release(release, second):
    for target in (release, second):
        subprocess.run([*ISOLATED_PYTHON, str(BUILDER), str(target)], cwd=target.parent,
                       check=True, capture_output=True)
    package = release.read_bytes()
    check(package == second.read_bytes(), "two builds produced different bytes")
    declared = runpy.run_path(str(BUILDER))["SOURCES"]
    expected = {p.name: p for p in declared}
    check(len(expected) == len(declared) and "__main__.py" not in expected, "ambiguous source manifest")
    with ZipFile(release) as app:
        names = app.namelist()
        check(sorted(names) == sorted((*expected, "__main__.py")), "unexpected zipapp files")
        for name, path in expected.items():
            check(path.suffix == ".py" and app.read(name) == path.read_bytes(), f"unexpected module {name}")
        check(app.read("__main__.py") == b"from load_world_resources import run_cli\n\nrun_cli()\n",
              "unexpected release entry point")
    return {"sha256": hashlib.sha256(package).hexdigest(), "python_files": len(names),
            "size_bytes": len(package), "repeated_build_identical": True}


def verify_interlocution_secondary(result):
    reference = json.loads(INTERLOCUTION_REFERENCE.read_text(encoding="utf-8"))
    registrations = result["registrations"]
    check(result["calendar_year"] == INTERLOCUTION_YEAR
          and result["prior_lunar_mapping"] == "unavailable"
          and [row["type"] for row in registrations] == list(range(5)), "unexpected cold-start state")
    check(registrations[1]["primary"]["status"] == "reused"
          and registrations[1]["primary"]["first_registration_line"] == registrations[0]["registration_line"],
          "task pool was not reused")

    def check_member(member, expected):
        source = member["source"]
        check(member["status"] == "parsed" and source["origin"] == "mb.dpk!/" + expected["member"]
              and source["root_block"] == expected["root_block"] and source["sha256"] == expected["sha256"]
              and source["size_bytes"] == expected["size_bytes"]
              and member["header_width"] == expected["header_columns"]
              and member["logical_records"] == expected["nonempty_data_records"]
              and member["width_counts"] == expected["nonempty_record_widths"],
              "unexpected structure for " + expected["member"])

    direct = reference["main_resources"]
    first, _, rookie, upgrade, holiday = registrations
    named = [first["primary"], rookie["primary"], *rookie["secondary"], upgrade["primary"],
             holiday["primary"], *holiday["secondary"]]
    for member in named:
        check_member(member, direct[PurePosixPath(member["path"]).name])
    check({PurePosixPath(member["path"]).name for member in named} == set(direct), "missing named members")
    leaves = holiday["holiday_leaves"]
    expected_leaves = reference["main_holiday_index_leaves"]["paths_in_index_order"]
    check([entry["path"] for entry in leaves] == [entry["request_path"] for entry in expected_leaves],
          "holiday index changed paths or order")
    ordered_members = named[:5]
    for leaf, expected in zip(leaves, expected_leaves):
        if expected["calendar_kind"] == "lunar":
            check(leaf["status"] == "skipped_lunar_map_unavailable" and "member" not in leaf,
                  "lunar leaf read before the calendar map")
        else:
            check_member(leaf["member"], expected["main_structure"])
            ordered_members.append(leaf["member"])
    ordered_members.extend(named[5:])
    check([item["path"] for item in result["read_order"]] == [member["path"] for member in ordered_members],
          "unexpected secondary read order")
    return {"named_members": len(named), "leaf_paths": len(leaves),
            "leaf_reads": len(ordered_members) - len(named),
            "lunar_paths_skipped": sum(leaf["selector"] == "lunar" for leaf in leaves)}


def verify_weather_examples(results):
    examples = {entry["scene_id"]: entry for entry in results}
    reference = json.loads(WEATHER_REFERENCE.read_text(encoding="utf-8"))["weather"]["scene_1_witness"]
    scene = examples[1]
    first = scene["entries"][0]
    admin = first["administrative_region"]
    check(scene["status"] == "found" and scene["scene_source"]["line"] == reference["scene_physical_line"]
          and len(scene["entries"]) == reference["effective_area_count"]
          and (first["area_id"], first["alias"], first["source"]["line"], first["administrative_key_raw"])
          == (reference["area_id"], reference["area_alias"], reference["area_physical_line"], reference["column_11_raw"])
          and admin["key"] == reference["table122_key"] and admin["source"]["line"] == reference["table122_physical_line"],
          "unexpected scene 1 area weather join")
    check(any(entry["area_id"] == 2014 and entry["administrative_region"]["status"] == "row_missing"
              for entry in scene["entries"]), "expected missing province for scene 1 area 2014")
    check(admin["weather"]["source"]["column"] == 9 and admin["weather"]["raw"].split("*")[:2] == ["10", "1"]
          and first["weather_input_gate"] == "weather_array_present",
          "unexpected first weather input array")
    empty, = [entry for entry in examples[17]["entries"] if entry["area_id"] == 101]
    check(empty["weather_input_gate"] == "skip_empty_weather_array", "expected empty weather array")
    check(examples[2147483647]["status"] == "scene_missing", "unknown scene weather query should report a missing scene")
    return {"scene_1_area_count": len(scene["entries"]), "first_area": first["area_id"], "first_province": admin["key"]}


def verify_passive_groups(result):
    expected = {"status": "loaded", "group_rows": 60, "empty_endpoints": 5, "references": 1135,
                "missing_references": 0, "zero_skill_ids": 935, "writes": 200, "overwrites": 162, "skills": 38}
    actual = {key: result[key] for key in expected}
    check(actual == expected, "unexpected passive group scan: " + str(actual))
    found, missing = result["queries"]
    witness = json.loads(CONSUMER_REFERENCE.read_text(encoding="utf-8"))["passive"]["skill_2046_witness"]["last_write"]
    check(found["status"] == "found" and (found["skill_id"], found["group_id"]) == (2046, 105)
          and found["group"]["table_id"] == 1041 and found["record"]["table_id"] == 1039
          and [found["skill_id"], found["group_id"], found["group"]["line"], found["record_key"], found["record"]["line"]]
          == witness
          and missing["status"] == "skill_missing", "unexpected passive group lookups")
    return actual


def verify_merchants(result):
    expected = json.loads(CONSUMER_REFERENCE.read_text(encoding="utf-8"))["merchant"]["totals"]
    check(result["registered_merchants"] == expected["registered_merchants"]
          and result["product_references"] == expected["references"]
          and result["merchant_statuses"]["deferred_type_3"] == expected["type_3_early_return_merchants"]
          and result["reference_statuses"] == {
              "candidate": expected["item_check_pass"], "missing_product": expected["product_missing"],
              "zero_item": expected["item_key_zero"], "missing_item": expected["item_missing"],
              "item_excluded": expected["item_flag_37_eq_1"]}
          and result["downstream_build"] == "unverified", "unexpected merchant projection coverage")
    original = json.loads(WEATHER_REFERENCE.read_text(encoding="utf-8"))["tables"]
    for key in ("95", "50"):
        source, = result["sources"][key]["members"]
        member = original[key]["effective_member"]
        check(source["location"] == member["member"].removeprefix(WORLD)
              and source["sha256"] == member["sha256"], "unexpected merchant input source for table " + key)
    first, excluded, deferred, absent = result["queries"]
    check(first["references"][1]["item_id"] == 2287 and first["references"][1]["status"] == "candidate"
          and any(item["product_id"] == 25893 and item["status"] == "item_excluded" for item in excluded["references"])
          and deferred["status"] == "deferred_type_3" and deferred["references"] == []
          and absent["status"] == "not_registered", "unexpected merchant query results")
    return {"merchants": result["registered_merchants"], "references": result["product_references"],
            **result["reference_statuses"]}


def verify_table_availability(result):
    infos = {entry["table_id"]: entry for entry in result["tables"]}
    check(result["namespace"] == "mb" and set(infos) == {1492, 1496, 1662}, "unexpected table-info selection")
    check(infos[1492]["status"] == "loaded" and infos[1492]["records"] == 208
          and infos[1492]["registration"]["requested_members"] == ["pet/pet_spirit.txt"]
          and infos[1492]["members"][0]["sha256"] == "be8afff8b40b8b36b424baeba6e5a137923a94ab59d96e915ed7738e6d8f7e87",
          "unexpected contents for the loaded pet-spirit table")
    for key, path, line, side, key_column, types in (
        (1496, ABSENT_TABLE_FILES["1496"][0], 868, 0, 0, 11),
        (1662, ABSENT_TABLE_FILES["1662"][0], 1028, 1, 1, 8),
    ):
        info = infos[key]
        registration = info["registration"]
        check(info["status"] == "missing_members" and info["records"] == info["indexed_keys"] == 0
              and info["members"] == [] and info["missing_members"] == registration["requested_members"] == [path]
              and (registration["index_line"], registration["side"], registration["key_column"],
                   registration["first_record"], len(registration["column_types"])) == (line, side, key_column, 1, types),
              f"unexpected availability for table {key}")
    return {str(key): {"status": info["status"], "records": info["records"],
                       "missing_members": info["missing_members"]} for key, info in infos.items()}


def verify_startup_script_report(report):
    check(report["state"] == "collected" and len(report["scenes"]) == 389, "unexpected startup script report scope")
    server = report["server"]
    scenes = {item["scene_id"]: item for item in report["scenes"]}
    check(server["phase"] == "after_scene_preload" and server["connection_key"] == "s_Server"
          and server["declaration"] == "void Server_Init()", "unexpected startup server callback")
    expected = (
        (server, 14, "static_candidate", 3, 4, 1985, "s_server.c",
         "28892e007621d6af205db69789bcba6e4820ba5cb8a924d62f87863821eab7f7"),
        (scenes[71], 25, "static_candidate", 79, 79, 1967, "specialuse_script/washi/c_washi.c",
         "ce73d41e0b9b5852bc3f1edee5910ac85d003d24b1a052533d082c42e1f12ab6"),
        (scenes[167], 25, "disabled", 11, 12, 1493, "specialuse_script/doushentan/c_cj_doushentan.c",
         "8da1300ed76c3096ef9bf75d6025a252dedf91ff3c908fe504f24d0d46ba538c"),
    )
    for request, slot, state, key, line, block, path, digest in expected:
        selected = request["selected_registration"]
        source, = request["sources"]
        check((request["slot"], request["state"], selected["row_key"], selected["line"]) == (slot, state, key, line)
              and source["resource"]["root_block"] == block and source["resource"]["sha256"] == digest
              and source["resource"]["origin"] == "script.dpk!/" + path,
              "unexpected source or registration for " + path)
    check(server["sources"][0]["matching_definitions"] == [{"path": "s_server.c", "line": 22}],
          "unexpected startup server declaration location")
    check(scenes[71]["source"]["raw"] == "washi" and scenes[167]["source"]["raw"] == "cj_doushentan",
          "unexpected table 123 source tokens")
    check(all(value is None for item in (server, *report["scenes"]) if "engine" in item
              for value in item["engine"].values()), "unexpected engine claim in a static report")
    coverage = json.loads((CATALOG.parent / "script-startup-reference/scene-coverage.json").read_text(encoding="utf-8"))
    states = {"no_module": "no_module", "registration_missing": "unregistered", "disabled": "disabled",
              "static_candidate": "enabled_with_member", "source_missing": "enabled_missing_member"}
    projection = []
    for scene in report["scenes"]:
        row = scene.get("selected_registration")
        sources = [[source["path"], "loose" if source["resource"]["source"] == "disk" else "package"]
                   for source in scene.get("sources", ())]
        projection.append([scene["scene_id"], scene["source"]["line"], scene["scene_type"],
                           scene.get("connection_key", ""), states[scene["state"]],
                           [row["row_key"], row["line"], row["flag_value"]] if row else None, sources])
    payload = "".join(json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n" for row in projection)
    digest = hashlib.sha256(payload.encode("ascii")).hexdigest()
    check(digest == coverage["projection_sha256"], "full ordered script startup projection differs")
    return {"scene_rows": len(scenes), "scene_states": report["scene_states"], "server_state": server["state"],
            "projection_sha256": digest}


def verify_common_startup(result):
    main, dynamic = result["main_tables"], result["dynamic_tables"]
    check((main["registered"], main["loaded_from_files"], main["missing_members"]) ==
          (826, 824, ABSENT_TABLE_FILES), "main table counts or missing-file details changed")
    check((dynamic["registered"], dynamic["loaded_from_files"], dynamic["missing_members"]) ==
          (61, 61, {}), "dynamic table verification failed")
    check(not (main["errors"] or dynamic["errors"] or result["resource_errors"] or result["unresolved_includes"]),
          "startup returned table, resource, or source include errors")
    check(result["named_refresh_files"] == {"npc-refresh": 416, "still-refresh": 133},
          "unexpected named refresh files")
    check(result["script_sources_and_headers"] == 1929, "unexpected script source and header count")
    chars = result["startup_characters"]
    check((chars["status"], chars["encoding"], chars["characters"], chars["data_lines"], chars["comment_lines"])
          == ("loaded", "GBK", 21811, 1507, 14), "unexpected startup character set")
    check(chars["source"]["sha256"] == "c1388ff5a3430d364990cf0eb044bd1612152332a396de99074e432c5d3f8ff6"
          and chars["source"]["origin"] == "mb.dpk!/etc/goodchar.txt", "unexpected startup character table source")
    locale = result["startup_locale"]
    check((locale["table_id"], locale["key"], locale["column"], locale["value"]) == (267, 2, 1, 1)
          and locale["source"]["sha256"] == "eaa1af22e4ee753eea745becb42fdd88e92d97f8b570a4ddaa18f2b44709bcbb",
          "unexpected world locale record")
    words = result["startup_word_lists"]
    for name, count, distinct, source, sha in (
        ("dynamic", 5, 5, "dynamicmb/badword.txt", "ef9edaa457536204af2b7d0ed965b4866ff1676e0ad8bd1da31e96369170eb10"),
        ("main", 10904, 6100, "mb.dpk!/etc/badword.txt", "86be1003ba85a951d4edc875200e3c1bd478f79161038f4ad93571a1cc4ff32d"),
    ):
        item = words[name]
        check((item["status"], item["data_lines"], item["distinct_words"], item["source"]["origin"],
               item["source"]["sha256"]) == ("loaded", count, distinct, source, sha),
              f"unexpected {name} startup word list")
    check(words["dynamic"]["switch"]["value"] == 1, "unexpected dynamic word-list switch")
    interlocution = result["interlocution"]
    check((interlocution["status"], interlocution["registration_count"]) == ("loaded", 5)
          and len(interlocution["references"]) == 6, "unexpected interlocution startup coverage")
    check(interlocution["source"]["origin"] == "mb.dpk!/server/script_excel/interlocution/config.txt"
          and interlocution["source"]["root_block"] == 7034
          and interlocution["source"]["sha256"] == "7a5fd70445ef30915fc75392f24b31ba468f5352cad7f13ca7c2df3f7f63b73d",
          "unexpected interlocution registration source")
    encoded = json.dumps(interlocution["registrations"], ensure_ascii=True, sort_keys=True,
                         separators=(",", ":")).encode("ascii")
    check(hashlib.sha256(encoded).hexdigest() == "ca494478a108300d209e7e6401db16b34316e0d2ddf125b1696cdb2c5805342c",
          "interlocution registration metadata differs")
    check(all(item["status"] == "located" for item in interlocution["references"].values()),
          "unexpected missing interlocution reference")
    return verify_interlocution_secondary(interlocution["secondary"])


def verify_result(result):
    script_startup = verify_startup_script_report(result["script_startup"])
    interlocution_secondary = verify_common_startup(result)
    main, dynamic = result["main_tables"], result["dynamic_tables"]
    locale, words = result["startup_locale"], result["startup_word_lists"]
    chars, interlocution = result["startup_characters"], result["interlocution"]
    weather = verify_weather_examples(result["area_weather"])
    passive = verify_passive_groups(result["passive_groups"])
    merchant = verify_merchants(result["merchants"])
    items = result["item_categories"]
    check((items["status"], items["rows"], items["indexed_rows"], items["categories"], items["skipped_empty"],
           items["skipped_invalid"], items["missing_members"]) == ("loaded", 41397, 4584, 346, 36813, 0, []),
          "unexpected table-41 category coverage")
    check(items["queries"] == [
        {"category": 121, "candidates": [{"item_id": 49143, "path": "item/item_list2.txt", "line": 19099},
                                         {"item_id": 16958, "path": "item/item_list.txt", "line": 11313}]},
        {"category": 0, "candidates": [{"item_id": 25001, "path": "item/item_list.txt", "line": 14646}]},
    ], "unexpected item-category members or source order")
    methods = result["method_groups"]
    check((methods["status"], methods["groups"], methods["methods"], methods["references"],
           methods["unresolved_references"], methods["trigger_references"], methods["unresolved_trigger_references"])
          == ("loaded", 9908, 16684, 16718, 0, 66521, 0), "unexpected method or trigger index coverage")
    check(methods["startup_admitted_triggers"] == 28426, "unexpected number of admitted startup triggers")
    check(methods["child_references"] == 3827 and
          methods["child_reference_status"] == {"found": 3818, "missing_unit": 8, "runtime_value": 1},
          "ordinary-method child reference counts differ")
    triggered, plain, out_of_range = methods["queries"]
    check(triggered["method_id"] == 10001 and
          [(link["trigger_id"], link["source"]["table_id"], link["source"]["line"])
           for link in triggered["triggers"]] == [(100003, 183, 4), (100002, 183, 3)],
          "unexpected ordering of paired trigger references")
    check([link["startup_admitted"] for link in triggered["triggers"]] == [False, True],
          "unexpected startup admission for ordinary-line trigger sample")
    check(triggered["triggers"][1]["child_unit"] == {"unit_id": 104, "status": "found",
                                                    "source": {"table_id": 199, "path": "skill/methodunit_data.txt",
                                                               "line": 105}}, "ordinary-method child target differs")
    no_child, runtime_child = methods["method_queries"]
    zero, = [entry["child_unit"] for entry in no_child["triggers"] if entry["trigger_id"] == 1200366]
    deferred, = [entry["child_unit"] for entry in runtime_child["triggers"] if entry["trigger_id"] == 402146]
    check(zero["unit_id"] == 0 and zero["status"] == "missing_unit"
          and (deferred["unit_id"], deferred["status"], deferred["runtime_key"]) == (-11598, "runtime_value", 1598),
          "ordinary-method zero/negative reference handling differs")
    check(plain["method_id"] == 10002 and plain["method"]["line"] == 3 and plain["triggers"] == [],
          "plain method source differs")
    check(out_of_range["status"] == "ordinal_out_of_range", "out-of-range method lookup succeeded")
    units = result["method_units"]
    check((units["status"], units["units"], units["trigger_references"], units["unresolved_trigger_references"],
           units["startup_admitted_triggers"], units["child_references"], units["resolved_child_references"])
          == ("loaded", 9823, 6479, 8, 5318, 620, 617), "unexpected method unit index coverage")
    linked, missing = units["queries"]
    match, = [entry for entry in linked["triggers"] if entry["trigger_id"] == 20073]
    check((linked["source"]["table_id"], linked["source"]["line"],
           match["source"]["table_id"], match["source"]["line"]) == (226, 68, 227, 75)
          and match["child_unit"] == {"unit_id": 14, "status": "found",
                                     "source": {"table_id": 199, "path": "skill/methodunit_data.txt", "line": 15}},
          "unit 6067 child reference differs")
    match, = [entry for entry in missing["triggers"] if entry["trigger_id"] == 61006]
    check(match["child_unit"] == {"unit_id": 0, "status": "missing_unit", "source": None},
          "unit 11684 missing child was not reported")
    workshop = result["pet_workshop"]
    check((workshop["status"], workshop["rows"], workshop["scan_upper_bound"], workshop["scanned_rows"],
           workshop["actor_entries"]) == ("loaded", 18, 219, 17, 0), "pet-workshop scan differs")
    check(workshop["sources"][0]["sha256"] == "bf28aa3468d5a202441cdc4dd3dbc087ac055642c8b62e0fbccd2b3489e52efe"
          and [(row["workshop_id"], row["status"]) for row in workshop["queries"]]
          == [(218, "scanned"), (219, "outside_scan")], "pet-workshop boundary or source differs")
    scenes = result["scenes"]
    areas = result["scene_areas"]
    check((areas["status"], areas["scenes"], areas["derived_scenes"], areas["changed_scenes"],
           areas["effective_references"], areas["missing_references"]) == ("loaded", 389, 385, 312, 1915, 0),
          "unexpected scene-area projection coverage")
    startup_ids = {str(key) for ids in STARTUP.values() for key in ids}
    check(set(scenes) == startup_ids | {"80", "96", "419"}, "unexpected scene ID set")
    preload_areas = [scenes[key]["business_areas"] for key in startup_ids]
    check(sum(entry["changed"] for entry in preload_areas) == 21
          and sum(entry["effective_count"] for entry in preload_areas) == 637, "unexpected preload scene-area lists")
    middle, north, fallback = areas["queries"]
    check((middle["original_count"], middle["effective_count"]) == (109, 123)
          and 24 in middle["original_ids"] and 24 not in middle["effective_ids"], "scene 1 area rewrite differs")
    check((north["original_count"], north["effective_count"], north["effective_ids"][0]) == (0, 40, 125),
          "scene 9 area rewrite differs")
    check(fallback["original_ids"] == fallback["effective_ids"] == [2123, 2124, 2125, 2126]
          and fallback["source"] == "scene_table", "scene 132 did not retain its original area list")
    for scene_type, ids in STARTUP.items():
        for key in ids:
            entry = scenes[str(key)]
            check(entry["type"] == scene_type and
                  entry["components"]["mark"]["root"] == "Root" and
                  entry["components"]["height"]["version"] == 100, f"preload failed for {key}")
    partial, absent = scenes["96"], scenes["419"]
    check(partial["directory"] == "fb_tianjie03a" and partial["available_files"] == 20
          and partial["missing"] == {"height": "missing_component"}
          and partial["components"]["mark"]["root"] == "Root" and partial["components"]["drt"]["nodes"] == 874,
          "missing-height scene failed to provide mark and DRT")
    check(absent["directory"] == "duikangceshi" and absent["available_files"] == 0
          and not absent["components"]
          and absent["missing"] == dict.fromkeys(("mark", "height", "drt"), "missing_directory"),
          "missing scene directory not identified")
    first, still, repeated = result["queries"]
    check(first == repeated, "repeated NPC lookup differs after mount close")
    marker_counts = []
    for query, kind, alias, count in ((first, "npc", "nhx_xsc_chendashanren", 1),
                                      (still, "still", "xsc_niaowo", 100)):
        check((query["scene"]["id"], query["area"]["id"], query["refresh_kind"], query["refresh_key"])
              == (80, 980, kind, 1), "unexpected resident query")
        record, = query["records"]
        check(record["match_status"] == "matched" and record["marker_alias"] == alias
              and len(record["markers"]) == count and all(point["alias"] == alias for point in record["markers"]),
              f"unexpected matched data for {kind}")
        refresh, marks = query["source_files"]["refresh"], query["source_files"]["marks"]
        check(refresh["source"] == "pack" and refresh["origin"] == "mb.dpk!/" + query["refresh_path"]
              and refresh["sha256"] == REFRESH_DIGESTS[kind], f"unexpected {kind} source")
        check(marks["source"] == "disk" and marks["origin"] == "resource/scn/fb_xiaosangcun/mark.xml"
              and marks["sha256"] == MARK_DIGEST, f"unexpected {kind} mark source")
        marker_counts.append(count)
    return {"main_registered": 826, "main_from_files": 824, "empty_missing": main["missing_members"],
            "script_startup": script_startup,
            "dynamic_from_files": 61, "named_refresh_files": result["named_refresh_files"],
            "script_sources_and_headers": result["script_sources_and_headers"],
            "preloaded_by_type": {t: len(ids) for t, ids in STARTUP.items()},
            "scene_96": {"files": 20, "missing": partial["missing"], "drt_nodes": 874},
            "scene_419": {"files": 0, "missing": absent["missing"]},
            "matched_markers": marker_counts, "matched_provenance_digests": 3,
            "repeated_npc_result_identical": True, "startup_characters": chars,
            "startup_locale": locale, "startup_word_lists": words, "item_categories": items,
            "method_groups": methods, "method_units": units, "pet_workshop": workshop,
            "interlocution": {"registrations": interlocution["registration_count"], "references": len(interlocution["references"]),
                             **interlocution_secondary},
            "area_weather": weather,
            "passive_groups": passive,
            "merchants": merchant,
            "scene_area_counts": {key: areas[key] for key in ("scenes", "changed_scenes", "effective_references")},
            "preloaded_scene_area_references": 637}


def verify_area_entry(install, release, data):
    def query(*selector):
        run = subprocess.run([*ISOLATED_PYTHON, release.name, str(data), "area-entry", *selector],
                             cwd=install, capture_output=True, check=True)
        return json.loads(run.stdout)

    area = query("--area", "2404")
    check((area["area_line"], area["script_key"], area["slot"], area["registration_status"]) ==
          (695, "a_zyt_step", 8, "slot_enabled"), "area 2404 registration differs")
    scene, = area["scenes"]
    check((scene["scene_id"], scene["map_directory"]) == (170, "fb_zhenyaota01"), "area owner differs")
    check(area["selected_registration"]["line"] == 626, "selected registration source differs")
    source, = area["source_candidates"]
    check(source["matching_definitions"] == [{"path": "casualcopy_script/zhenyaota/a_zyt_step.c", "line": 22}],
          "entry declaration source differs")
    rows = query("--module", "a_zyt_step")
    expected = [*zip(range(2404, 2413), range(695, 704)), *zip(range(3171, 3180), range(894, 903))]
    check([(int(row["area_id_raw"]), row["line"]) for row in rows] == expected, "module areas differ")
    summary = query("--summary")
    check(summary["area_records"] == 1300 and summary["records_by_slot_registration"] ==
          {"slot_enabled": 280, "disabled": 2, "registration_absent": 989, "empty_alias": 29},
          "area registration counts differ")
    return {"area_id": area["area_id"], "module_area_rows": len(rows), **summary}


def check_without_input(install, release, data):
    # Exercise the shipped API in another isolated interpreter. After leaving
    # the mount, move this verifier's temporary archive out of the input path.
    program = r"""
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from resource_mount import WorldResources
from method_groups import METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS
from world_snapshot import WorldSnapshot
from startup_scripts import startup_script_report
data = Path(sys.argv[2])
with WorldResources(data, ("mb", "dynamicmb", "script", "scn")) as resources:
    snapshot = WorldSnapshot.load(resources, scene_ids=(96,), preload=True, navigation=True,
                                  components=("mark",), query_scene_ids=(80,),
                                  main_ids=(41, 50, 95, 121, 122, 123, 149, 267, 308, 1041, 1039, 1492, 1496, 1662,
                                            *METHOD_GROUP_INPUTS, *METHOD_UNIT_INPUTS), dynamic_ids=(22,),
                                  interlocution_year=int(sys.argv[3]))
data.rename(data.with_name("detached-data.tar.gz"))
npc = snapshot.query(80, 980, "npc", 1)
still = snapshot.query(80, 980, "still", 1)
navs = [snapshot.navigation(scene) for scene in snapshot.scenes if scene not in (80, 96)]
mesh_count = sum(path.endswith(".dnm") for nav in navs for path in nav.requests)
mesh_faces = len(snapshot.navigation(80).components["area/09051.dnm"]["faces"])
chars = snapshot.startup_characters.table.characters
scene_rows = snapshot.data.scene_areas.scenes
effective = "".join(f"{scene_id}\t{'*'.join(map(str, row.effective_ids))}\n"
                    for scene_id, row in sorted(scene_rows.items()))
areas_sha = hashlib.sha256(effective.encode("ascii")).hexdigest()
methods = snapshot.data.method_groups
resolved = methods.resolve(1, 1)
unit_links = snapshot.data.method_units.query(6067)["triggers"]
child = next(link["child_unit"] for link in unit_links if link["trigger_id"] == 20073)
method_child = methods.query(1, 0)["triggers"][1]["child_unit"]
interlocution = snapshot.interlocution.summary()
holiday = snapshot.interlocution_secondary["registrations"][-1]
weather_checks = []
weather_values = []
weather_preload = []
weather_states = {}
weather_gate_names = {"weather_array_present": "nonempty_column_9", "skip_empty_weather_array": "empty_column_9",
                      "skip_missing_area_row": "missing_area", "skip_missing_administrative_row": "missing_province"}
for scene_id, scene in sorted(scene_rows.items()):
    weather_states[scene_id] = []
    for area in snapshot.data.area_weather.query(scene_id)["entries"]:
        province = area["administrative_region"]
        datum = [scene_id, area["ordinal"], area["area_id"], area["administrative_key_raw"]]
        weather_values.append(datum)
        if scene.scene_row.cells[3] in ("1", "33"):
            weather_preload.append(datum)
        weather_checks.append([*datum[:3], province["key"], province["source"]["line"] if province["source"] else None])
        raw = province["weather"]["raw"] if province["weather"] else ""
        weather_states[scene_id].append([*weather_checks[-1], weather_gate_names[area["weather_input_gate"]],
                                         [int(token) for token in raw.split("*")] if raw else []])
weather_in_order = [row for scene_id in scene_rows for row in weather_states[scene_id]]
preload_in_order = [row for scene_id, scene in scene_rows.items() if scene.scene_row.cells[3] in ("1", "33")
                    for row in weather_states[scene_id]]
passive_witnesses = [[skill, match.group_id, match.group.line, match.record_key, match.skill.line]
                     for skill, match in sorted(snapshot.data.passive_groups.assignments.items())]
products = snapshot.data.main.manager.tables[50].by_key
merchants = snapshot.data.merchants
merchant_candidates = [[merchant.merchant_id, merchant.merchant_type, ref.ordinal, ref.product_id, ref.item_id,
                        merchant.source.line, ref.product_source.line, ref.item_source.path, ref.item_source.line,
                        int(products[ref.product_id].cells[4] or 0)]
                       for merchant in merchants.entries for ref in merchant.candidates()]
def digest(rows):
    return hashlib.sha256("".join(json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n"
                                  for row in rows).encode("ascii")).hexdigest()
print(json.dumps([data.exists(), len(npc["records"][0]["markers"]), len(still["records"][0]["markers"]),
                  npc == snapshot.query(80, 980, "npc", 1), len(navs), mesh_count, mesh_faces,
                  snapshot.scenes[96].navigation_error["path"], len(chars),
                  [chr(ch) in chars for ch in (0x41, 0x30, 0x4e2d, 0x3000, 0x2603)],
                  snapshot.startup_locale["value"],
                  [snapshot.startup_word_lists[name].table.data_lines for name in ("dynamic", "main")],
                  [item.item_id for item in snapshot.data.item_categories.candidates(121)], areas_sha,
                  [resolved.table_id, resolved.row.line],
                  [link["trigger_id"] for link in methods.query(1, 0)["triggers"]],
                  [entry.trigger_id for entry in methods.startup_events(10001)[0]],
                  [child["unit_id"], child["source"]["table_id"], child["source"]["line"]],
                  method_child["unit_id"], snapshot.data.pet_workshop.summary()["scanned_rows"],
                  interlocution["registration_count"], len(interlocution["references"]),
                  sum(leaf["status"] == "parsed" for leaf in holiday["holiday_leaves"]),
                  sum(leaf["status"] == "skipped_lunar_map_unavailable" for leaf in holiday["holiday_leaves"]),
                  holiday["secondary"][0]["logical_records"], len(weather_values), len(weather_preload),
                  digest(weather_values), digest(weather_preload), digest(weather_checks),
                  digest(weather_in_order), digest(preload_in_order),
                  digest(row for row in weather_in_order if row[6]),
                  digest(row for row in preload_in_order if row[6]),
                  snapshot.data.passive_groups.query(2046)["group_id"],
                  len(passive_witnesses), digest(row[:2] for row in passive_witnesses), digest(passive_witnesses),
                  len(merchant_candidates), digest(merchant_candidates),
                  [[key, info["status"], info["records"], info["missing_members"]]
                   for key in (1492, 1496, 1662) for info in (snapshot.data.main.table_info(key),)],
                  startup_script_report(snapshot.data)["server"]["sources"][0]["resource"]["sha256"]]))
"""
    run = subprocess.run([*ISOLATED_PYTHON, "-c", program, release.name, data.name, str(INTERLOCUTION_YEAR)],
                         cwd=install, capture_output=True, check=True)
    weather = json.loads(WEATHER_REFERENCE.read_text(encoding="utf-8"))["weather"]
    consumers = json.loads(CONSUMER_REFERENCE.read_text(encoding="utf-8"))
    full, selected = (consumers["weather"][key] for key in ("all_scene_area_references", "preload_area_references"))
    check(json.loads(run.stdout) == [False, 1, 100, True, 27, 493, 705, "area/height.float",
                                    21811, [True, True, True, False, False], 1, [5, 10904], [49143, 16958],
                                    "75498b4af3a1f87ed849da30661b44c3ce1d651769d946d80784d4eee39ebf7b",
                                    [182, 3], [100003, 100002], [100002], [14, 199, 15], 104, 17, 5, 6, 101, 13, 39,
                                    weather["weather_input_occurrences"], weather["preload_weather_input_occurrences"],
                                    weather["weather_input_stream_sha256"], weather["preload_weather_input_stream_sha256"],
                                    weather["table122_lookup"]["ordered_scene_ordinal_area_province_and_physical_line_sha256"],
                                    full["ordered_state_sha256"], selected["ordered_state_sha256"],
                                    full["ordered_nonempty_column_9_input_sha256"], selected["ordered_nonempty_column_9_input_sha256"],
                                    105, 38, consumers["passive"]["final_skill_group_sha256"],
                                    consumers["passive"]["last_write_provenance_sha256"],
                                    consumers["merchant"]["totals"]["item_check_pass"],
                                    consumers["merchant"]["accepted_order_sha256"],
                                    [[1492, "loaded", 208, []],
                                     [1496, "missing_members", 0, ABSENT_TABLE_FILES["1496"]],
                                     [1662, "missing_members", 0, ABSENT_TABLE_FILES["1662"]]],
                                    "28892e007621d6af205db69789bcba6e4820ba5cb8a924d62f87863821eab7f7"],
          "resident queries or startup data differ with the input path removed")


def verify_scene_height(install, release, data):
    run = subprocess.run([*ISOLATED_PYTHON, release.name, data.name, "scene", "--id", "80",
                          "--at-mark", "xsc_niaowo", "0"], cwd=install, capture_output=True)
    check(run.returncode == 0, run.stderr.decode("utf-8", "replace"))
    scene = json.loads(run.stdout)
    check(scene["count"] == 100 and scene["point"]["position"] == [2344.04, 11.0585, 1394.77],
          "unexpected scene marker")
    check(scene["method"] == "bilinear" and abs(scene["height"] - 10.264551980209363) < 1e-12,
          "terrain sample differs from the independent four-corner interpolation")
    expected = {
        "fb_xiaosangcun/mark.xml": "6a961537224d0b82d4f16cdd8e4746c7bd76063a2eadf97423076a4fe26577e9",
        "fb_xiaosangcun/area/height.float": "5b2b647775616f7c2c95cf5358a9226344813603f2904826298e4dd5ee22b15a",
    }
    check({path: info["sha256"] for path, info in scene["sources"].items()} == expected,
          "unexpected marker and terrain source digests")
    return {"scene": 80, "alias": scene["alias"], "index": scene["index"], "height": scene["height"]}


def verify_navigation(install, release, data):
    command = [*ISOLATED_PYTHON, release.name, data.name, "scene", "--navigation", "--id"]
    run = subprocess.run([*command, "80"], cwd=install, capture_output=True, check=True)
    nav = json.loads(run.stdout)
    mesh_ids = ("09030", "09040", "09041", "09042", "09050", "09051", "09052", "09053")
    ordered = ["area/height.float", "area/recttree.drt", "area/sitelist.txt",
               *(f"area/{key}.dnm" for key in mesh_ids), "area/relation.dar"]
    check(nav["requests"] == ordered and nav["unreferenced_meshes"] == ["area/09043.dnm"],
          "unexpected navigation request order or unreferenced meshes")
    check(nav["trailer"] == 12, "unexpected site list trailer")
    prefix = "resource/scn/fb_xiaosangcun/"
    with CATALOG.open(encoding="utf-8-sig", newline="") as source:
        expected = {path.removeprefix(prefix): digest for path, _, digest, *_ in csv.reader(source, delimiter="\t")
                    if path.startswith(prefix) and path.removeprefix(prefix) in ordered}
    check(len(expected) == len(ordered) and
          {path: info["sha256"] for path, info in nav["sources"].items()} == expected,
          "navigation resource digests differ from the frozen catalog")
    failed = subprocess.run([*command, "96"], cwd=install, capture_output=True)
    check(failed.returncode == 2 and b"fb_tianjie03a/area/height.float" in failed.stderr,
          "scene 96 did not fail on missing terrain")
    return {"scene": 80, "listed_meshes": len(mesh_ids), "matched_sources": len(expected),
            "unreferenced_meshes": nav["unreferenced_meshes"], "missing_terrain_scene": 96}


def verify_resident_scene_process(install, release, data):
    command = [*ISOLATED_PYTHON, release.name, data.name, "serve-scenes", "--scene-id", "96", "--scene-id", "80",
               "--scene-id", "81", "--synthetic-actors", "--startup-callback-fixture", "enabled"]
    detached = data.with_name("resident-detached.tar.gz")
    with subprocess.Popen(command, cwd=install, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        Thread(target=collect, daemon=True).start()

        def receive(timeout=10):
            line = lines.get(timeout=timeout)
            check(line is not None, "resident scene process stopped before replying")
            return json.loads(line)

        def request(operation, **fields):
            process.stdin.write(json.dumps({"op": operation, **fields}) + "\n")
            process.stdin.flush()
            return receive()

        try:
            status = receive(timeout=240)
            check(status["event"] == "startup" and status["state"] == "degraded" and status["ready_scenes"] == 2
                  and status["scenes"]["80"]["state"] == "ready"
                  and status["scenes"]["81"]["state"] == "ready"
                  and status["scenes"]["96"]["navigation_error"]["path"] == "area/height.float",
                  "unexpected resident startup state")
            probe = status["startup_callback_fixture"]
            diagnostics = probe["diagnostics"]
            check(probe["phase"] == "after_scene_initialization" and probe["state"] == "called"
                  and diagnostics["scope"] == "local_python_compiler_fixture"
                  and diagnostics["worker"]["pid"] == process.pid
                  and diagnostics["compilation"]["status"] == "compiled"
                  and diagnostics["slot_read"]["value"] == 0 and diagnostics["callback"]["call_count"] == 1,
                  "unexpected startup callback fixture evidence")
            data.rename(detached)
            check(not data.exists() and process.poll() is None, "resident process did not stay running after storage detached")
            check(request("status")["result"]["ready_scenes"] == 2, "resident status differs after storage detached")
            check(request("status")["result"]["startup_callback_fixture"] == probe,
                  "reading the resident status changed callback evidence")
            scene = request("scene", scene_id=80)["result"]
            check(scene["navigation"]["status"] == "loaded" and len(scene["navigation"]["requests"]) == 12,
                  "resident navigation summary differs")
            check(request("areas", scene_id=80)["ok"], "resident areas unavailable")
            check(not request("height", scene_id=96, x=2344.04, z=1394.77)["ok"], "scene 96 height unexpectedly exists")
            check(not request("scene", scene_id=999999)["ok"], "unselected scene unexpectedly available")
            process.stdin.write("not json\n")
            process.stdin.flush()
            check(not receive()["ok"], "invalid request unexpectedly accepted")
            point = request("marker", scene_id=80, alias="xsc_niaowo", index=0)["result"]["point"]
            check(point["position"] == [2344.04, 11.0585, 1394.77], "resident marker differs")
            height = request("height", scene_id=80, x=2344.04, z=1394.77)["result"]["height"]
            check(abs(height - 10.264551980209363) < 1e-12, "resident terrain height differs")
            for kind, count in (("npc", 1), ("still", 100)):
                refresh = request("refresh", scene_id=80, area_id=980, kind=kind, key=1)["result"]
                check(len(refresh["records"][0]["markers"]) == count, "resident refresh record differs")
            verify_synthetic_actor_process(request, point["position"], height)
            check(request("shutdown") == {"ok": True, "result": {"state": "stopped"}}, "unexpected shutdown response")
            check(process.wait(timeout=10) == 0, "resident process did not exit cleanly")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if detached.exists():
                detached.rename(data)
    return {"ready_scenes": [80, 81], "failed_scene": 96, "queries_after_storage_detached": True,
            "synthetic_actor_lifecycle_verified": True, "startup_callback_fixture_calls": 1, "clean_shutdown": True}


def verify_synthetic_actor_process(request, marker_position, terrain_height):
    first = request("actor.create", identity="test-actor")["result"]
    check(first == {"identity": "test-actor", "generation": 1}, "unexpected first test actor handle")
    check(request("actor.create", identity="test-actor")["result"] == first, "duplicate creation changed the generation")
    check(request("actor.members", scene_id=80)["result"]["members"] == [], "unplaced actor became a scene member")
    marker = {"alias": "xsc_niaowo", "index": 0}
    check(request("actor.enter", handle=first, scene_id=96, **marker)["error"] == "scene_not_ready",
          "failed scene permitted actor entry")
    check(request("actor.enter", handle=first, scene_id=80, **{**marker, "index": 100})["error"]
          == "marker_position_unavailable", "invalid marker permitted actor entry")
    check(request("actor.get", handle=first)["result"]["placement"] is None
          and request("actor.members", scene_id=80)["result"]["members"] == [],
          "rejected entry changed actor or scene membership")
    placed = request("actor.enter", handle=first, scene_id=80, **marker)["result"]
    check(placed["placement"]["xyz"] == marker_position
          and placed["placement"]["scene"] == {"scene_id": 80, "instance_id": "local"}
          and abs(placed["terrain_height"] - terrain_height) < 1e-12, "test actor placement differs from resident data")
    check(request("actor.enter", handle=first, scene_id=80, **marker)["result"] == placed,
          "retrying actor entry changed the result")
    check(request("actor.members", scene_id=80)["result"]["members"] == [first]
          and request("actor.members", scene_id=81)["result"]["members"] == [],
          "actor membership did not retain scene identity")
    check(request("actor.remove", handle=first)["result"]["status"] == "removed"
          and request("actor.remove", handle=first)["result"]["status"] == "already_removed"
          and request("actor.members", scene_id=80)["result"]["members"] == [], "actor removal left stale state")
    second = request("actor.create", identity="test-actor")["result"]
    check(second == {**first, "generation": 2}, "recreated actor reused a stale handle")
    replacement = request("actor.enter", handle=second, scene_id=81, **marker)["result"]
    for operation in ("actor.get", "actor.enter", "actor.remove"):
        check(request(operation, handle=first, scene_id=96, **marker)["error"] == "stale_generation",
              "stale actor request was not rejected before scene validation")
    check(request("actor.members", scene_id=81)["result"]["members"] == [second]
          and request("actor.get", handle=second)["result"]["placement"] == replacement["placement"],
          "old requests changed the replacement actor")
    check(request("actor.remove", handle=second)["result"]["status"] == "removed"
          and request("actor.members", scene_id=81)["result"]["members"] == [], "replacement actor was not removed")


def verify(archive):
    started = monotonic()
    with tempfile.TemporaryDirectory(prefix="world-release-test-") as temporary:
        root = Path(temporary)
        install = root / "install"
        install.mkdir()
        release, data = install / "world-resources.pyz", install / "data.tar.gz"
        inputs = make_data_archive(archive, data)
        package = build_release(release, root / "second.pyz")
        print(f"Verified {inputs['total_files']} data files and {package['python_files']} Python files. "
              "Running full startup.", file=sys.stderr, flush=True)
        check(set(install.iterdir()) == {data, release}, "unexpected isolated installation contents")
        command = [*ISOLATED_PYTHON, release.name, data.name, "boot", "--preload-scenes",
                   "--script-startup",
                   "--scene-id", "96", "--scene-id", "419", "--component", "mark", "--component", "height",
                   "--component", "drt", "--query", "80", "980", "npc", "1", "--query", "80", "980", "still", "1",
                   "--query", "80", "980", "npc", "1", "--item-category", "121", "--item-category", "0",
                   "--scene-areas", "1", "--scene-areas", "9", "--scene-areas", "132",
                   "--area-weather", "1", "--area-weather", "17", "--area-weather", "2147483647",
                   "--passive-group", "2046", "--passive-group", "2147483647",
                   "--merchant", "1", "--merchant", "61", "--merchant", "244", "--merchant", "2147483647",
                   "--method-group", "1", "0", "--method-group", "1", "1", "--method-group", "1", "2",
                   "--method-unit", "6067", "--method-unit", "11684", "--method-id", "120101",
                   "--method-id", "40385", "--pet-workshop", "218", "--pet-workshop", "219",
                   "--interlocution-year", str(INTERLOCUTION_YEAR)]
        boot_started = monotonic()
        run = subprocess.run(command, cwd=install, capture_output=True)
        if run.returncode:
            raise RuntimeError(f"isolated CLI exit {run.returncode}: {run.stderr.decode('utf-8', 'replace')[-3000:]}")
        results = verify_result(json.loads(run.stdout))
        boot_seconds = round(monotonic() - boot_started, 2)
        print("Full startup passed. Checking area-entry commands and resident queries.",
              file=sys.stderr, flush=True)
        area_entries = verify_area_entry(install, release, data)
        scene_height = verify_scene_height(install, release, data)
        navigation = verify_navigation(install, release, data)
        resident_process = verify_resident_scene_process(install, release, data)
        table_query = [*ISOLATED_PYTHON, release.name, data.name, "table-info", "mb", "1492", "1496", "1662"]
        table_info = verify_table_availability(json.loads(subprocess.check_output(table_query, cwd=install)))
        check_without_input(install, release, data)
        return {"release": package, "data_archive": inputs, "result": results, "area_entries": area_entries,
                "scene_height": scene_height,
                "navigation": navigation,
                "resident_scene_process": resident_process,
                "table_availability": table_info,
                "cli_exit_code": run.returncode,
                "cli_stdout_sha256": hashlib.sha256(run.stdout).hexdigest(),
                "resident_queries_after_input_detached": True,
                "resident_navigation_after_input_detached": {"preloaded_scenes": 27, "mesh_requests": 493},
                "cli_seconds": boot_seconds,
                "total_seconds": round(monotonic() - started, 2)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="the original catalogued xunxian.tar.gz")
    print(json.dumps(verify(parser.parse_args().archive.resolve()), indent=2))
