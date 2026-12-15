"""Stage item-use results for a single v11 character save."""

from dataclasses import dataclass
import secrets
import struct

from inventory_runtime import BAG_BOXES, inventory_cell_exists, inventory_units_at
from gateway_world_entry import encode_player_attribute
from item_categories import ITEM_TABLE
from pixel_script_vm import PixelScriptVM, WorldScriptHost, parse_pixel_script, preprocess_script
from player_save_codec import (
    ITEM_FIELDS, ITEM_POSITION_STRIDE, read_player_attributes, read_player_inventory, update_player_attribute,
    update_player_item_units,
)
from read_table import parse_int, typed_value
from resident_world_clock import LOGIC_STEP_MS
from starter_inventory import STARTER_ITEM, encode_item_add
from startup_scripts import TABLE_ID, _make_request


LEVEL_TABLE = 32
EXPERIENCE_ATTRIBUTE = 41
ITEM_USE_TABLES = (LEVEL_TABLE, 43, 63, 966)
GIFT_SCRIPT_ID = 1311
SUCCESS_TEMP = 48
MAIN_BAG = 1


@dataclass(frozen=True)
class PendingItemUse:
    item_id: int
    template: int
    animation: int
    steps: int
    keep_item: bool
    experience_grant: int = 0
    acting_skill: int = 0


class GiftInventory:
    def __init__(self, manager, units, capacities, now):
        self.items = manager.table(ITEM_TABLE)
        self.original = units
        self.units = units.copy()
        self.capacities = capacities
        self.now = now
        self.packets = []

    def matching(self, template, box):
        for unit in self.units.values():
            _, key, item_id, pos, _, _, count = ITEM_FIELDS.unpack_from(unit)
            if key == template and pos // ITEM_POSITION_STRIDE == box:
                yield item_id, pos, count

    def count(self, template, box):
        return sum(count for _, _, count in self.matching(template, box))

    def _set_count(self, item_id, pos, count):
        if count:
            unit = bytearray(self.units[item_id])
            struct.pack_into("<H", unit, 18, count)
            self.units[item_id] = bytes(unit)
            self.packets.append(struct.pack("<BBBHH", 0x71, 0xCC, 2, pos, count))
        else:
            del self.units[item_id]
            self.packets.append(struct.pack("<BBBH", 0x71, 0xCC, 1, pos))

    def add(self, values, box, *, notice=1):
        if box not in (MAIN_BAG, 3) or len(values) % 2:
            return False
        before, packet_count = self.units.copy(), len(self.packets)
        for template, quantity in zip(values[::2], values[1::2]):
            if not self._grant(template, quantity, box, notice):
                self.units = before
                del self.packets[packet_count:]
                return False
        return True

    def _grant(self, template, quantity, box, notice):
        if not 0 < quantity <= 65535:
            return False
        cells = self.items.row(template).cells
        limit = parse_int(cells[34].strip() or "1")
        durability = parse_int(cells[18].strip() or "0")
        if not 1 <= limit <= 65535 or not 0 <= durability <= 65535:
            return False
        binding = parse_int(cells[42].strip() or "0")
        # Packed, calendar-expiry and logout-expiry grants use other native constructors.
        if cells[41].strip() or parse_int(cells[40].strip() or "0") < 0:
            return False
        remaining = quantity
        for item_id, pos, count in sorted(self.matching(template, box), key=lambda item: item[1]):
            amount = min(remaining, max(0, limit - count))
            if amount:
                remaining -= amount
                self._set_count(item_id, pos, count + amount)
            if not remaining:
                break
        occupied = {struct.unpack_from("<H", unit, 12)[0] for unit in self.units.values()}
        first = box * ITEM_POSITION_STRIDE
        for pos in range(first, first + min(self.capacities.get(box, 0), ITEM_POSITION_STRIDE)):
            if not remaining:
                break
            if pos in occupied:
                continue
            item_id = secrets.randbits(64)
            while not item_id or item_id in self.units or item_id in self.original:
                item_id = secrets.randbits(64)
            count = min(remaining, limit)
            created = self.now if cells[39].strip() or cells[40].strip() else 0
            unit = STARTER_ITEM.pack(1, 0, template, item_id, pos, durability, durability, count,
                                     8 if binding == 2 else 0, created)
            self.units[item_id] = unit
            self.packets.append(encode_item_add(unit))
            remaining -= count
        if remaining:
            return False
        self.packets.append(struct.pack("<BBBHHB", 0x71, 0xCC, 4, template, quantity, notice))
        return True

    def remove_template(self, template, count, box):
        matches = sorted(self.matching(template, box), key=lambda item: item[1])
        if count < 0 or sum(amount for _, _, amount in matches) < count:
            return False
        for item_id, pos, amount in matches:
            if not count:
                break
            used = min(amount, count)
            self._set_count(item_id, pos, amount - used)
            count -= used
        return True

    def save(self, blob):
        updates = [unit for key, unit in self.units.items()
                   if key in self.original and self.original[key] != unit]
        added = [unit for key, unit in self.units.items() if key not in self.original]
        return update_player_item_units(blob, updates, added=added, removed=self.original.keys() - self.units.keys())


class ItemUseRuntime:
    def __init__(self, world, instance):
        self.manager = world.main.manager
        self.instance = instance
        self.prepare_experience_item = None
        registry = self.manager.table(TABLE_ID)
        self.script_key = registry.row(GIFT_SCRIPT_ID).cells[2]
        binding = _make_request(registry, world.scripts, world.script_sources, (13,))(self.script_key, 13)
        if binding["state"] != "static_candidate":
            raise ValueError("unable to bind the configured gift Item_Use callback")
        self.program = parse_pixel_script(preprocess_script(world.scripts, binding["sources"][0]["path"])["source"])

    def begin(self, save, position, scene_id):
        units, capacities = read_player_inventory(save)
        if not inventory_cell_exists(position, capacities, BAG_BOXES):
            return None
        unit, = inventory_units_at(units, position)
        if unit is None:
            return None
        _, template, item_id, _, _, _, count = ITEM_FIELDS.unpack_from(unit)
        cells = self.manager.table(ITEM_TABLE).row(template).cells
        use_id = parse_int(cells[30].strip() or "0")
        if not count or not use_id or unit[20] & 0xF0:
            return None
        use = self.manager.table(43).row(use_id).cells
        if any(value.strip() for value in (*use[3:10], *use[13:16])):
            return None
        use_type = parse_int(use[1])
        parameter = parse_int(use[2])
        experience_grant = 0
        if use_type == 3 and parameter == GIFT_SCRIPT_ID:
            self.manager.table(966).row(template)
        elif (use_type == 27 and parameter > 0 and self.prepare_experience_item is not None
              and parse_int(cells[42].strip() or "0") in (0, 2)):
            experience_grant = parameter
        else:
            return None
        atbs = read_player_attributes(save)
        level = atbs.get(1, 0)
        minimum = parse_int(cells[11].strip() or "0")
        maximum = parse_int(use[17].strip() or "0")
        required_camp = parse_int(use[16].strip() or "0")
        excluded, included = (typed_value(use[index], 4) if use[index].strip() else [] for index in (18, 19))
        if (level < minimum or (maximum and level > maximum) or required_camp
                or atbs.get(7, 1) <= 0 or scene_id in excluded or (included and scene_id not in included)):
            return None
        animation = parse_int(use[12].strip() or "33")
        animation_cells = self.manager.table(63).row(animation).cells
        acting_skill = parse_int(animation_cells[6].strip() or "0") if len(animation_cells) > 6 else 0
        steps = max(3, parse_int(use[11].strip() or "0") * (1000 // LOGIC_STEP_MS))
        if steps > 65535:
            return None
        return PendingItemUse(item_id, template, animation, steps, parse_int(use[10].strip() or "0") == 1,
                              experience_grant, acting_skill)

    def finish(self, save, pending, player_id, scene_id, now):
        units, capacities = read_player_inventory(save)
        unit = units.get(pending.item_id)
        if unit is None:
            return None
        _, template, _, position, _, _, count = ITEM_FIELDS.unpack_from(unit)
        if self.begin(save, position, scene_id) != pending:
            return None
        inventory = GiftInventory(self.manager, units, capacities, now)
        if pending.experience_grant:
            atbs = read_player_attributes(save)
            level = self.manager.table(LEVEL_TABLE).row(atbs[1]).cells
            result = self.prepare_experience_item(
                atbs.get(EXPERIENCE_ATTRIBUTE, 0), pending.experience_grant, parse_int(level[3]),
                parse_int(level[1]), count, pending.keep_item,
            )
            if result is None:
                return None
            experience, remaining = result
            save = update_player_attribute(save, EXPERIENCE_ATTRIBUTE, experience)
            inventory.packets.append(encode_player_attribute(EXPERIENCE_ATTRIBUTE, experience))
        else:
            if not self._run_gift_script(inventory, player_id, template):
                return None
            remaining = count - int(not pending.keep_item)
        if remaining != count:
            inventory._set_count(pending.item_id, position, remaining)
            inventory.packets.append(struct.pack("<BBBHHB", 0x71, 0xCC, 5, template, count - remaining, 7))
        return inventory.save(save), inventory.packets

    def _run_gift_script(self, inventory, player_id, template):
        host = WorldScriptHost(tables=self.manager, scenes={self.instance: {}},
                               players={player_id: {"item_use_inventory": inventory}},
                               current_script_key=self.script_key, current_script_id=GIFT_SCRIPT_ID)
        PixelScriptVM(self.program, host=host).call("Item_Use", self.instance, player_id, template, 0, 0)
        return host.players[player_id].get("dword_temp", {}).get(SUCCESS_TEMP) == 1
