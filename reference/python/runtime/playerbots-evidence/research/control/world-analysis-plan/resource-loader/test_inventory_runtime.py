import struct
from types import SimpleNamespace
import unittest

from equipment_runtime import flat_equipment_attributes, move_saved_equipment
from inventory_runtime import move_saved_inventory
from item_use_runtime import GiftInventory, ItemUseRuntime
from player_save_codec import (
    append_player_quest_unit, encode_player_save, grant_player_skills, read_player_attributes, read_player_inventory,
    read_player_items, read_player_quest_units, seed_player_inventory, update_player_attributes, update_player_quest_status,
)
from native_transport import decode_world_skill_task
from trial_combat import Crystal, TrialCombat, TrialSkill


def item_unit(item_id, template, position, quantity):
    unit = bytearray(b"\xa5" * 140)
    struct.pack_into("<HQ4H", unit, 2, template, item_id, position, 3, 5, quantity)
    return bytes(unit)


class InventoryMoveTests(unittest.TestCase):
    def make_save(self, *items):
        return seed_player_inventory(encode_player_save(), items, {1: 30, 4: 24, 5: 0})

    def test_move_and_swap_preserve_raw_units_and_reject_invalid_moves(self):
        a, b = item_unit(1, 40, 200, 2), item_unit(2, 41, 201, 3)
        save = self.make_save(a, b)
        stack_limit = self.fail
        for source, destination, quantity in ((200, 230, 0), (200, 1000, 0), (200, 1800, 0),
                                               (202, 200, 0), (200, 200, 0), (200, 202, 1)):
            self.assertIsNone(move_saved_inventory(save, source, destination, quantity, stack_limit))

        save, packets = move_saved_inventory(save, 200, 800, 0, stack_limit)
        self.assertEqual(packets, [bytes.fromhex("71cc03c8002003")])
        save, packets = move_saved_inventory(save, 201, 800, 3, stack_limit)
        self.assertEqual(packets, [bytes.fromhex("71cc03c9002003")])
        units, _ = read_player_inventory(save)
        self.assertEqual(units[1], a[:12] + struct.pack("<H", 201) + a[14:])
        self.assertEqual(units[2], b[:12] + struct.pack("<H", 800) + b[14:])

    def test_merge_keeps_remainder_then_deletes_the_empty_source(self):
        a, b = item_unit(1, 40, 200, 5), item_unit(2, 40, 201, 4)
        save = self.make_save(a, b)
        save, packets = move_saved_inventory(save, 200, 201, 0, lambda _: 6)
        self.assertEqual(packets, [bytes.fromhex("71cc02c9000600"), bytes.fromhex("71cc02c8000300")])
        self.assertEqual({key: item["quantity"] for key, item in read_player_items(save).items()}, {1: 3, 2: 6})
        save, packets = move_saved_inventory(save, 200, 201, 0, lambda _: 10)
        self.assertEqual(packets, [bytes.fromhex("71cc02c9000900"), bytes.fromhex("71cc01c800")])
        units, _ = read_player_inventory(save)
        self.assertEqual(units, {2: b[:18] + struct.pack("<H", 9) + b[20:]})


class EquipmentMoveTests(unittest.TestCase):
    def setUp(self):
        staff = [""] * 43
        for index, value in {2: 100, 9: 4, 10: 6, 11: 1, 19: 6, 42: 1}.items():
            staff[index] = str(value)
        robe = staff.copy()
        for index, value in {2: 203, 9: "", 10: "", 19: "", 20: 1, 42: 2}.items():
            robe[index] = str(value)
        rows = {8913: SimpleNamespace(cells=staff), 2026: SimpleNamespace(cells=robe)}
        self.tables = SimpleNamespace(manager=SimpleNamespace(table=lambda _: SimpleNamespace(row=rows.__getitem__)))

    def test_wear_binding_and_flat_attributes_follow_staff_between_bag_and_equipment(self):
        staff = item_unit(11, 8913, 200, 1)
        robe = item_unit(22, 2026, 1803, 1)
        staff = staff[:20] + b"\x00" + staff[21:]
        start = update_player_attributes(encode_player_save(), {1: 1, 33: 4, 42: 6})
        save = seed_player_inventory(start, [staff, robe], {1: 30, 9: 22})
        wrong_career = update_player_attributes(save, {42: 7})
        self.assertIsNone(move_saved_equipment(self.tables, wrong_career, 200, 9))
        self.assertIsNone(move_saved_equipment(self.tables, save, 200, 1803))
        packed = seed_player_inventory(start, [staff[:20] + b"\x10" + staff[21:]], {1: 30, 9: 22})
        self.assertIsNone(move_saved_equipment(self.tables, packed, 200, 9))
        self.assertEqual(flat_equipment_attributes(self.tables, save)[14], 0)
        worn, packets = move_saved_equipment(self.tables, save, 200, 9)
        self.assertEqual(packets, [bytes.fromhex("71cc03c8001207"), bytes.fromhex("71cc0612070501000000")])
        self.assertEqual(read_player_items(worn)[11]["position_code"], 1810)
        self.assertTrue(read_player_items(worn)[11]["bound"])
        self.assertEqual([flat_equipment_attributes(self.tables, worn)[i] for i in (14, 15)], [6, 1])
        taken_off, packets = move_saved_equipment(self.tables, worn, 1810, 200)
        self.assertEqual(packets, [bytes.fromhex("71cc031207c800")])
        self.assertEqual(read_player_inventory(taken_off)[0], {11: staff[:20] + b"\x08" + staff[21:], 22: robe})
        self.assertEqual([flat_equipment_attributes(self.tables, taken_off)[i] for i in (14, 15)], [0, 1])

    def test_occupied_bag_cell_checks_and_binds_the_replacement(self):
        def unbound(unit):
            return unit[:20] + b"\x00" + unit[21:]

        staff = unbound(item_unit(11, 8913, 1810, 1))
        replacement = unbound(item_unit(12, 8913, 200, 1))
        robe = unbound(item_unit(13, 2026, 201, 1))
        start = update_player_attributes(encode_player_save(), {1: 1, 33: 4, 42: 6})
        save = seed_player_inventory(start, [staff, replacement, robe], {1: 30, 9: 22})
        self.assertIsNone(move_saved_equipment(self.tables, save, 1810, 201))
        swapped, packets = move_saved_equipment(self.tables, save, 1810, 200)
        self.assertEqual(packets, [bytes.fromhex("71cc031207c800"), bytes.fromhex("71cc0612070501000000")])
        items = read_player_items(swapped)
        self.assertEqual((items[11]["position_code"], items[12]["position_code"]), (200, 1810))
        self.assertTrue(items[12]["bound"])


class GiftInventoryTests(unittest.TestCase):
    def test_configured_experience_item_stages_attribute_and_the_consumed_instance_together(self):
        item = [""] * 43
        item[30], item[42] = "16285", "2"
        recipe = [""] * 20
        recipe[1], recipe[2], recipe[11] = "27", "500", "2"
        tables = {
            32: {1: ["1", "800", "4", "1000000"]},
            41: {11829: item},
            43: {16285: recipe},
            63: {33: []},
        }
        runtime = ItemUseRuntime.__new__(ItemUseRuntime)
        runtime.manager = SimpleNamespace(
            table=lambda key: SimpleNamespace(
                row=lambda row: SimpleNamespace(cells=tables[key][row]),
            ),
        )
        runtime.prepare_experience_item = lambda *args: None
        unit = item_unit(1, 11829, 203, 1)
        unit = unit[:20] + b"\x08" + unit[21:]
        start = update_player_attributes(encode_player_save(), {1: 1, 41: 50})
        save = seed_player_inventory(start, [unit], {1: 30})
        pending = runtime.begin(save, 203, 133)
        self.assertEqual((pending.animation, pending.steps, pending.experience_grant), (33, 50, 500))
        self.assertIsNone(runtime.finish(save, pending, 1, 133, 10))

        def prepare(*args):
            self.assertEqual(args, (50, 500, 1000000, 800, 1, False))
            return 550, 0

        runtime.prepare_experience_item = prepare
        updated, packets = runtime.finish(save, pending, 1, 133, 10)
        self.assertEqual(read_player_attributes(updated)[41], 550)
        self.assertEqual(read_player_inventory(updated)[0], {})
        self.assertEqual(packets, [
            bytes.fromhex("71b6290026020000"),
            bytes.fromhex("71cc01cb00"),
            bytes.fromhex("71cc05352e010007"),
        ])
        self.assertIsNone(runtime.finish(updated, pending, 1, 133, 10))

    def test_full_bag_rolls_back_an_earlier_reward_stack_update(self):
        cells = [""] * 43
        cells[34] = "200"
        cells[42] = "2"
        rows = {40: SimpleNamespace(cells=cells), 41: SimpleNamespace(cells=cells)}
        manager = SimpleNamespace(table=lambda _: SimpleNamespace(row=rows.__getitem__))
        unit = item_unit(1, 40, 200, 3)
        inventory = GiftInventory(manager, {1: unit}, {1: 1}, 10)
        self.assertFalse(inventory.add([40, 2, 41, 1], 1))
        self.assertEqual(inventory.units, {1: unit})
        self.assertEqual(inventory.packets, [])
        self.assertTrue(inventory.add([40, 2], 1))
        self.assertEqual(inventory.count(40, 1), 5)
        self.assertEqual(inventory.packets, [bytes.fromhex("71cc02c8000500"), bytes.fromhex("71cc042800020001")])


class TrialCombatTests(unittest.TestCase):
    def test_captured_basic_attack_reach_facing_and_partial_health(self):
        combat = TrialCombat.__new__(TrialCombat)
        crystal = Crystal((667.75, 348.6, 475.25), 1, 11, size=0.5)
        combat.character_size = lambda template: {57: 0.25}[template]
        combat.crystals = {76: crystal}
        combat.skills = {4007: TrialSkill(7.5, 8706, 1, 5, 0, 2, 0, 0.6, 0.3)}
        combat.requirements = {(6, 4007): ((1810, 8913),)}
        combat.levels = {1: SimpleNamespace()}
        saved = update_player_attributes(encode_player_save(), {0: 57, 1: 1, 7: 100, 42: 6})
        saved, _ = grant_player_skills(saved, [4007])
        saved = seed_player_inventory(saved, [item_unit(12, 8913, 1810, 1)], {9: 22})
        task = {"skill_id": 4007, "target_id": 76}
        for x, accepted in ((667.75, True), (659.5, True), (659.49, False), (637.75, False)):
            with self.subTest(x=x):
                self.assertEqual(combat.begin(saved, (x, 350, 475.25), task, {76: "npc"}, 75)
                                 is not None, accepted)
        origin = (661.519287, 348.6, 474.305359)
        facing, cast = combat.begin(saved, origin, task, {76: "npc"}, 75)
        self.assertEqual(facing, bytes.fromhex("71834b000681"))
        self.assertEqual(cast[:9], bytes.fromhex("71884b00a70f4c0002"))
        self.assertEqual(cast[13:15], bytes.fromhex("0601"))
        updated, health, public, own, loot = combat.hit(saved, 76, 4007)
        self.assertEqual((updated, health, own, loot), (saved, 6, [], False))
        self.assertEqual(public, [bytes.fromhex("71854c00083600000000000000000000000000"),
                                  bytes.fromhex("71914c000500000005")])
        crystal.health = 1
        updated, health, public, own, loot = combat.hit(saved, 76, 4007)
        self.assertEqual((updated, health, own, loot), (saved, 0, [], False))
        self.assertEqual(public[0][:7], bytes.fromhex("71854c00080000"))
        self.assertEqual(read_player_quest_units(updated), {})

    def test_captured_target_cast_rejects_unknown_targets_and_persists_skill_cost_and_kill_progress(self):
        packet = bytes.fromhex("4a02a10f2a0000000000000000000000000000000000000000000000"
                               "07b425449456ae43bdbeea431600000000002022b4000000")
        task = decode_world_skill_task(packet)
        self.assertEqual((task["skill_id"], task["target_id"], task["area_id"], task["client_tick"]),
                         (4001, 42, 0x2220000000000016, 180))
        combat = TrialCombat.__new__(TrialCombat)
        combat.character_size = lambda template: {57: 0.25}[template]
        combat.crystals = {42: Crystal((20, 0, 0), 1, 11, size=0.5)}
        combat.skills = {4001: TrialSkill(9, 20, 1, 22, 13, 0, 1.44, 1.96, 0.3),
                         4007: TrialSkill(7.5, 8706, 1, 5, 0, 2, 0, 0.6, 0.3)}
        combat.item = 880
        combat.requirements = {(6, 4001): ((1811, 8007),)}
        combat.levels = {1: SimpleNamespace()}
        saved = update_player_attributes(encode_player_save(), {0: 57, 1: 1, 42: 6, 7: 100, 8: 160})
        saved, _ = grant_player_skills(saved, [4001])
        saved = seed_player_inventory(saved, [item_unit(12, 8007, 1811, 1)], {9: 22})
        saved = append_player_quest_unit(saved, 2401, 1, 0)
        saved = update_player_quest_status(saved, 2401, 2)
        self.assertIsNone(combat.begin(saved, (10, 0, 0), task, {}, 75))
        self.assertIsNone(combat.begin(saved, (60, 0, 0), task, {42: "npc"}, 75))
        self.assertIsNone(combat.begin(saved, (10, 0, 0), task, {42: "npc"}, 75))
        self.assertIsNotNone(combat.begin(saved, (10.25, 0, 0), task, {42: "npc"}, 75))
        facing, cast = combat.begin(saved, (11, 0, 0), task, {42: "npc"}, 75)
        self.assertEqual(facing, bytes.fromhex("71834b000e81"))
        self.assertEqual((len(cast), cast[:9]), (31, bytes.fromhex("71884b00a10f2a0000")))
        launched, mana = combat.pay_cost(saved, 4001)
        self.assertEqual(mana, bytes.fromhex("71b6080093000000"))
        self.assertEqual(read_player_quest_units(launched)[2401][5], 0)
        updated, health, public, own, loot = combat.hit(launched, 42, 4001)
        self.assertEqual(health, 0)
        self.assertTrue(loot)
        self.assertEqual(public[0], bytes.fromhex("71852a00080000000000000000000000000000"))
        self.assertEqual(public[1], bytes.fromhex("71912a001600000005"))
        self.assertEqual(own[-1], bytes.fromhex("71b70c61090100"))
        self.assertEqual(read_player_attributes(updated)[8], 147)
        self.assertEqual(read_player_quest_units(updated)[2401][5], 1)

    def test_projectile_travel_truncates_to_logic_steps_with_one_step_minimum(self):
        skill = TrialSkill(9, 20, 1, 22, 13, 0, 1.44, 1.96, 0.3)
        for distance, seconds in ((0, 0.04), (0.59, 0.04), (0.61, 0.08),
                                  (6.301915, 0.84), (6.468997, 0.84), (7.77, 1.0)):
            with self.subTest(distance=distance):
                self.assertAlmostEqual(skill.travel_delay(distance), seconds)
