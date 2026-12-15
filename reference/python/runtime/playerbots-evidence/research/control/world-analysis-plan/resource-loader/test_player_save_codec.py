import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest

LOADER_DIR = Path(__file__).resolve().parent
if str(LOADER_DIR) not in sys.path:
    sys.path.insert(0, str(LOADER_DIR))
from player_save_codec import (
    HEADER, PINNED_SCHEMA_SHA256, SCHEMA_FIELDS, PlayerSaveError,
    append_player_quest_unit, decode_player_save, encode_player_save, grant_player_skills, player_save_for_client,
    read_player_attributes, read_player_dword_flags, read_player_items, read_player_quest_status, read_player_quest_units,
    relocate_player_save, resolve_player_landing, update_player_attribute, update_player_dword_flags,
    read_player_shortcut_properties, read_player_skills, remove_player_quest_unit, seed_player_shortcuts,
    set_dead_area, update_player_quest_status, update_quest_progress,
)
from gateway_world_entry import encode_load_data, encode_player_attribute


PHASE2_LIFECYCLE = LOADER_DIR.parents[2] / "phase2" / "lifecycle"


class PlayerSaveCodecTests(unittest.TestCase):
    def test_soldier_auto_slot_update_preserves_other_types_and_handles_clear(self):
        from player_save_codec import (read_soldier_auto, update_soldier_auto, _encode_array,
                                       encode_player_save, PlayerSaveError)
        seed = encode_player_save()
        def prop(cells):
            return _encode_array(cells, property_id=86, fmt="H")
        original = seed[:-1] + prop({2: 7265}) + b"\x02\x56\0" + prop({4: 7277, 25: 9000}) + b"\xff"
        self.assertEqual(read_soldier_auto(original, 21), [0, 0])
        changed = update_soldier_auto(original, 21, [7273, 7265])
        self.assertEqual(read_soldier_auto(changed, 22), [7277, 0])
        self.assertEqual(read_soldier_auto(changed, 21), [7273, 7265])
        self.assertEqual(changed, seed[:-1] + prop({2: 7273, 3: 7265, 4: 7277, 25: 9000}) + b"\xff")
        self.assertIs(update_soldier_auto(changed, 21, [7273, 7265]), changed)
        for _ in range(10):
            changed = update_soldier_auto(changed, 21, [0, 0])
            changed = update_soldier_auto(changed, 21, [7273, 7265])
        self.assertEqual(changed.count(b"\x20\x56\0"), 1)
        with self.assertRaises(PlayerSaveError):
            read_soldier_auto(seed[:-1] + prop({26: 1}) + b"\xff", 20)

    def test_dead_area_is_a_scalar_and_survives_location_updates(self):
        initial = update_player_attribute(encode_player_save(only_id=7, scene_id=80), 30, 99)
        self.assertEqual(set_dead_area(initial, 0), initial)
        fallen = set_dead_area(initial, 2)
        self.assertEqual(fallen, initial[:-1] + bytes.fromhex("011e000200ff"))
        located = relocate_player_save(fallen, scene_id=80, gzs_index=1, position_xyz=(10, 2, 30))
        self.assertEqual(decode_player_save(located)["safe_fields"]["dead_area_id"], 2)
        raised = set_dead_area(located, 0)
        self.assertEqual(len(raised), len(located))
        self.assertEqual(read_player_attributes(raised)[30], 99)
        self.assertEqual(decode_player_save(raised)["safe_fields"]["dead_area_id"], 0)
        for invalid in (-1, 65536, True):
            with self.assertRaises(PlayerSaveError):
                set_dead_area(initial, invalid)

    def test_character_list_uses_native_projection_for_a_progressed_save(self):
        preview_path = LOADER_DIR.parents[1] / "server-minimal" / "fixtures" / "char_record.bin"
        captured = preview_path.read_bytes()[12:]
        clean = captured if captured.endswith(b"\xff") else captured + b"\xff"
        active = update_player_quest_status(append_player_quest_unit(clean, 2401, 27, 0), 2401, 2)
        progressed, _ = grant_player_skills(active, (4001, 4007, 15))
        progressed, _ = seed_player_shortcuts(progressed, [(0, 2, 4007), (10, 2, 4001)])
        progressed = update_player_dword_flags(progressed, {55: 5})
        preview = player_save_for_client(progressed, full_attributes=True)
        self.assertEqual(preview, clean[:-1])
        world = player_save_for_client(progressed, snapshot_items=True) + b"\xff"
        self.assertEqual(read_player_quest_status(world, 2401), 2)
        self.assertEqual(read_player_quest_units(world)[2401][3], 27)
        self.assertEqual(read_player_skills(world), {4001: 1, 4007: 1, 15: 1})
        self.assertEqual(read_player_shortcut_properties(world), {22: {0: 2, 10: 2}, 23: {0: 4007, 10: 4001}})
        self.assertEqual(read_player_dword_flags(world)[55], 5)

    def test_default_shortcuts_match_native_arrays_and_preserve_existing_layout(self):
        defaults = [(0, 2, 4007), (10, 2, 4001), (20, 1, 47837), (21, 1, 2029)]
        saved, seeded = seed_player_shortcuts(encode_player_save(), defaults)
        self.assertTrue(seeded)
        self.assertEqual(saved[5:-1], bytes.fromhex(
            "2016002204022224022324080101212017002204a70f2224a10f232408ddbaed0721"
        ))
        self.assertEqual(read_player_shortcut_properties(player_save_for_client(saved), frame_bounded=True),
                         {22: {0: 2, 10: 2, 20: 1, 21: 1}, 23: {0: 4007, 10: 4001, 20: 47837, 21: 2029}})
        cleared = saved[:-1] + bytes.fromhex("021600021700ff")
        self.assertEqual(read_player_shortcut_properties(cleared), {22: {}, 23: {}})
        self.assertEqual(seed_player_shortcuts(cleared, defaults), (cleared, False))

    def test_native_skill_units_and_quest_update_survive_wire_projection(self):
        saved = encode_player_save()
        saved, learned = grant_player_skills(saved, (4001, 4007, 15, 4001))
        self.assertEqual(learned, (4001, 4007, 15))
        self.assertIn(bytes.fromhex("104b00130100a10f0100130100a70f01001301000f00010011"), saved)
        self.assertEqual(grant_player_skills(saved, learned), (saved, ()))
        self.assertEqual(read_player_skills(player_save_for_client(saved), frame_bounded=True),
                         {4001: 1, 4007: 1, 15: 1})
        saved = append_player_quest_unit(saved, 2401, 27, 0)
        saved = update_quest_progress(saved, 2401, 1, 1)
        self.assertEqual(read_player_quest_units(saved)[2401], (0, 0, 2401, 27, 0, 1, 0, 0))
        self.assertEqual(read_player_quest_units(remove_player_quest_unit(saved, 2401)), {})
    def test_original_world_auto_uses_utf8_and_frame_boundary(self):
        name = "网关测试甲"
        disk = encode_player_save(only_id=21, account_id=43, character_name=name, safe_atbs={42: 5})
        opaque = struct.pack("<BHI", 1, 8, 0x12345678)
        disk = disk[:-1] + opaque + b"\xff"
        wire = player_save_for_client(disk)
        self.assertIn(name.encode("gbk"), disk)
        self.assertIn(name.encode("utf-8"), wire)
        self.assertTrue(wire.endswith(opaque))
        self.assertEqual(decode_player_save(wire + b"\xff")["safe_atbs"], {"42": 5})
        with self.assertRaises(ValueError):
            encode_load_data(wire, mode=0, flag=0, value=0)
        self.assertEqual(encode_load_data(wire, mode=0, flag=0, value=0, frame_bounded=True)[9:], wire)

    def test_client_projection_coalesces_legacy_zero_delta_attributes(self):
        # The disk reader accepts old adjacent single writes. The client rejects delta zero.
        legacy = HEADER + b"\x20\x0a\x00\x22\x04" + struct.pack("<i", 4)
        legacy += b"\x22\x00" + struct.pack("<i", 1) + b"\x21\xff"
        expected = HEADER + b"\x20\x0a\x00\x23\x04\x08" + struct.pack("<ii", 4, 1) + b"\x21"
        self.assertEqual(player_save_for_client(legacy), expected)
        self.assertEqual(encode_player_save(safe_atbs={0: 4, 1: 1}), expected + b"\xff")
        self.assertEqual(decode_player_save(legacy)["safe_atbs"],
                         decode_player_save(expected + b"\xff")["safe_atbs"])

    def test_relocate_preserves_other_records_and_handles_cleared_position(self):
        base = encode_player_save(only_id=21, account_id=43, scene_id=96, position_xyz=(1, 2, 3),
                                  character_name="验收", safe_atbs={42: 5})
        unchanged = struct.pack("<BHI", 1, 8, 0x12345678) + struct.pack("<BH", 2, 2)
        original = base[:-1] + unchanged + b"\xff"
        updated = relocate_player_save(original, scene_id=80, gzs_index=1, position_xyz=(10, 20, 30))
        self.assertIn(unchanged, updated)
        self.assertIn("验收".encode("gbk"), updated)
        decoded = decode_player_save(updated)
        self.assertEqual(decoded["identity"], {"only_id": 21, "account_id": 43})
        self.assertEqual(decoded["safe_atbs"], {"42": 5})
        self.assertEqual(decoded["safe_fields"],
                         {"last_pos_x": 10.0, "last_pos_y": 20.0, "last_pos_z": 30.0, "scene_id": 80, "gzs_index": 1})

    def test_read_player_attributes_preserves_signed_values_and_honors_clear(self):
        slot7 = b"\x20\x0a\x00\x22\x20" + struct.pack("<i", 300) + b"\x21"
        clear = b"\x02\x0a\x00"
        slot9 = b"\x20\x0a\x00\x22\x28" + struct.pack("<i", -5) + b"\x21"
        saved = HEADER + slot7 + clear + slot9 + b"\xff"

        self.assertEqual(read_player_attributes(saved), {9: -5})
        self.assertEqual(encode_player_attribute(9, -5), b"\x71\xb6\x09\x00\xfb\xff\xff\xff")

    def test_dword_flag_update_preserves_unrelated_save_records(self):
        saved = encode_player_save(only_id=21, account_id=43, scene_id=133, safe_atbs={1: 5})
        seeded = update_player_dword_flags(saved, {55: 1, 56: 0xFFFFFFFF})
        updated = update_player_dword_flags(seeded, {55: 2})

        self.assertTrue(updated.startswith(seeded[:-1]))
        self.assertEqual(read_player_dword_flags(updated), {55: 2, 56: 0xFFFFFFFF})
        self.assertEqual(read_player_attributes(updated), {1: 5})
        self.assertEqual(update_player_dword_flags(updated, {55: 2}), updated)
        self.assertEqual(read_player_dword_flags(update_player_dword_flags(updated, {55: 0}))[55], 0)
        with self.assertRaises(PlayerSaveError):
            update_player_dword_flags(saved, {256: 1})

    def test_quest_completion_preserves_neighboring_packed_flags_and_attributes(self):
        saved = encode_player_save(only_id=21, scene_id=133, safe_atbs={1: 12})
        neighbor = update_player_quest_status(saved, 2401, 2)
        completed = update_player_quest_status(neighbor, 2400, 1)
        awarded = update_player_attribute(completed, 75, 100)

        self.assertTrue(awarded.startswith(completed[:-1]))
        self.assertEqual(read_player_quest_status(awarded, 2400), 1)
        self.assertEqual(read_player_quest_status(awarded, 2401), 2)
        self.assertEqual(read_player_attributes(awarded), {1: 12, 75: 100})
        self.assertEqual(update_player_quest_status(awarded, 2400, 1), awarded)

    def test_active_quest_list_replays_later_updates_and_preserves_other_properties(self):
        saved = update_player_quest_status(encode_player_save(only_id=21), 2400, 1)
        added = append_player_quest_unit(saved, 2401, 123456, 0)
        self.assertTrue(added.startswith(saved[:-1]))
        self.assertEqual(read_player_quest_units(added), {2401: (0, 0, 2401, 123456, 0, 0, 0, 0)})
        with self.assertRaisesRegex(PlayerSaveError, "QUEST_ALREADY_ACTIVE"):
            append_player_quest_unit(added, 2401, 654321, 0)
        with self.assertRaisesRegex(PlayerSaveError, "QUEST_DUPLICATE_ONLY_ID"):
            append_player_quest_unit(added, 2402, 123456, 0)

        progress = struct.pack("<BBHQ4H", 0, 0, 2401, 123456, 1, 0, 0, 0)
        updated = added[:-1] + b"\x10\x4d\x00\x12" + progress + b"\x11\xff"
        self.assertEqual(read_player_quest_units(updated)[2401][4], 1)
        deleted = updated[:-1] + b"\x10\x4d\x00\x14" + struct.pack("<H", 2401) + b"\x11\xff"
        cleared = updated[:-1] + b"\x02\x4d\x00\xff"
        for blob in (deleted, cleared):
            self.assertEqual(read_player_quest_units(blob), {})
            self.assertEqual(read_player_quest_status(blob, 2400), 1)
        with self.assertRaises(PlayerSaveError):
            read_player_quest_units(added[:-5])

    def test_saved_item_replay_reads_full_width_quantity_and_id_and_honors_removal(self):
        item_id = 0xFEDCBA9876543210
        prefix = struct.pack("<BBHQ4H", 0, 32, 880, item_id, 603, 11, 22, 300)
        unit = prefix + bytes([0x9D]) + b"\xaa\xbb\xcc" + bytes(range(116))
        updated_unit = bytearray(unit)
        struct.pack_into("<HHHH", updated_unit, 12, 205, 10, 22, 299)
        group = b"\x10\x4a\x00"
        save = HEADER + group + b"\x13" + unit + b"\x11\xff"
        expected = {"template_id": 880, "position_code": 603, "box": 3, "slot": 3, "quantity": 300,
                    "wear": 11, "max_wear": 22, "reserve": 32, "info_color": 5, "bound": True, "pack": 9}
        self.assertEqual(read_player_items(save), {item_id: expected})
        self.assertEqual(read_player_items(save[:-1], frame_bounded=True), {item_id: expected})
        with self.assertRaisesRegex(PlayerSaveError, "MISSING_TERMINAL_FF"):
            read_player_items(save[:-1])
        updated = save[:-1] + group + b"\x12" + updated_unit + b"\x11\xff"
        self.assertEqual(read_player_items(updated), {
            item_id: {**expected, "position_code": 205, "box": 1, "slot": 5, "quantity": 299, "wear": 10}
        })
        deleted = updated[:-1] + group + b"\x14" + struct.pack("<Q", item_id) + b"\x11\xff"
        cleared = updated[:-1] + b"\x02\x4a\x00\xff"
        for blob in (deleted, cleared):
            self.assertEqual(read_player_items(blob), {})
            self.assertEqual(player_save_for_client(blob, snapshot_items=True), HEADER)
        updated_unit[0] = 1
        updated_unit[21:24] = bytes(3)
        expected_wire = HEADER + group + b"\x13" + updated_unit + b"\x11"
        self.assertEqual(player_save_for_client(updated, snapshot_items=True), expected_wire)
        self.assertEqual(read_player_items(expected_wire, frame_bounded=True), read_player_items(updated))
        lobby = player_save_for_client(updated, full_attributes=True)
        self.assertEqual(read_player_items(lobby, frame_bounded=True), {})
        with self.assertRaises(PlayerSaveError):
            read_player_items(save[:50], frame_bounded=True)

    def test_embedded_schema_matches_pinned_phase2_schema_exactly(self):
        schema_path = PHASE2_LIFECYCLE / "player-save-schema.json"
        raw = schema_path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), PINNED_SCHEMA_SHA256)
        fields = json.loads(raw)["fields"]
        expected = {int(key): (value["kind"], value["width"]) for key, value in fields.items()}
        self.assertEqual(SCHEMA_FIELDS, expected)

    def test_encode_decode_roundtrip_and_cross_check_phase2_projection(self):
        spec = importlib.util.spec_from_file_location(
            "player_save_projection_oracle", PHASE2_LIFECYCLE / "player-save-projection.py",
        )
        oracle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(oracle)

        only_id = 35465847065742785
        account_id = 35465847065742783
        blob = encode_player_save(
            only_id=only_id,
            account_id=account_id,
            scene_id=71,
            gzs_index=9,
            position_xyz=(596.922, 5.0, 631.924),
            total_play_time=12345,
            last_leave_time=1700000000,
            safe_atbs={0: 70, 42: 500, 59: -3},
        )
        decoded = decode_player_save(blob)
        projected = oracle.project(blob, expected_character_id=only_id, expected_account_id=account_id)

        self.assertTrue(decoded["version11_header"])
        self.assertTrue(decoded["terminal_ff"])
        self.assertEqual(decoded["stream_sha256"], projected["stream_sha256"])
        self.assertEqual(decoded["safe_fields"], projected["safe_fields"])
        self.assertEqual(decoded["safe_atbs"], projected["safe_atbs"])
        self.assertEqual(decoded["safe_fields"]["scene_id"], 71)
        self.assertEqual(decoded["safe_fields"]["gzs_index"], 9)
        self.assertEqual(decoded["identity"], {"only_id": only_id, "account_id": account_id})
        self.assertTrue(projected["onlyid_matches_if_present"])
        self.assertTrue(projected["accountid_matches_if_present"])
        self.assertEqual(decoded["safe_atbs"], {"0": 70, "42": 500, "59": -3})

    def test_resolve_landing_restores_valid_or_falls_back_to_safe_point(self):
        terrain71 = SimpleNamespace(sample=lambda x, z: 5.0, height=lambda x, z: 5.0)
        snapshot = SimpleNamespace(scenes={71: SimpleNamespace(components={"height": terrain71})})

        valid = decode_player_save(encode_player_save(scene_id=71, position_xyz=(596.922, 5.0, 631.924)))
        restored = resolve_player_landing(snapshot, valid, fallback_scene_id=71, fallback_xyz=(100.0, 5.0, 100.0))
        self.assertEqual(restored["status"], "restored_saved_position")
        self.assertEqual((restored["scene_id"], restored["terrain_height"]), (71, 5.0))

        unloaded_scene = decode_player_save(encode_player_save(scene_id=80, position_xyz=(2400.0, 10.0, 1400.0)))
        fallback = resolve_player_landing(
            snapshot, unloaded_scene, fallback_scene_id=71, fallback_xyz=(596.922, 5.0, 631.924),
        )
        self.assertEqual(fallback["status"], "fallback_safe_point")
        self.assertEqual((fallback["scene_id"], fallback["reason"]), (71, "scene_not_ready"))

        oob = decode_player_save(encode_player_save(scene_id=71, position_xyz=(5000.0, 5.0, 631.924)))
        fallback_oob = resolve_player_landing(snapshot, oob, fallback_scene_id=71, fallback_xyz=(596.922, 5.0, 631.924))
        self.assertEqual((fallback_oob["status"], fallback_oob["reason"]), ("fallback_safe_point", "position_out_of_bounds"))
        self.assertEqual(resolve_player_landing(snapshot, oob), {"status": "landing_unavailable", "reason": "position_out_of_bounds"})

    def test_rejects_corrupted_or_noncanonical_streams(self):
        with self.assertRaises(PlayerSaveError) as bad_hdr:
            decode_player_save(b"\x00\x00\x00\x00\x00\xff")
        self.assertEqual(bad_hdr.exception.code, "PLAYER_STREAM_HEADER")

        valid = encode_player_save(scene_id=71)
        with self.assertRaises(PlayerSaveError) as trailing:
            decode_player_save(valid + b"\x00")
        self.assertEqual(trailing.exception.code, "TRAILING_STREAM_BYTES")

        with self.assertRaises(PlayerSaveError) as truncated:
            decode_player_save(valid[:-1])
        self.assertEqual(truncated.exception.code, "MISSING_TERMINAL_FF")

        # Non-canonical varuint for small array index delta in property 10.
        noncanonical = HEADER + struct.pack("<BH", 32, 10) + b"\x22\x05\x00" + struct.pack("<i", 1) + b"\x21\xff"
        with self.assertRaises(PlayerSaveError) as noncanon_err:
            decode_player_save(noncanonical)
        self.assertEqual(noncanon_err.exception.code, "NONCANONICAL_VARUINT")

        nan_pos = HEADER + struct.pack("<BHf", 1, 1, float("nan")) + b"\xff"
        with self.assertRaises(PlayerSaveError) as nan_err:
            decode_player_save(nan_pos)
        self.assertEqual(nan_err.exception.code, "NONFINITE_POSITION")
