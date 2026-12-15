"""Move ordinary equipment and project its flat attribute contribution."""

import struct

from inventory_runtime import (
    BAG_BOXES, encode_inventory_move, inventory_cell_exists, inventory_swap_units, inventory_units_at,
)
from item_categories import ITEM_TABLE
from player_save_codec import (
    ITEM_FIELDS, ITEM_POSITION_STRIDE, read_player_attributes, read_player_inventory, read_player_items,
    update_player_item_units,
)
from read_table import parse_int, typed_value
from starter_inventory import EQUIPMENT_SLOTS


EQUIP_BOX = 9
ORDINARY_SLOTS = {
    **{category: position for category, position in EQUIPMENT_SLOTS.items() if category != 101},
    200: 1800, 201: 1801, 204: 1804, 205: 1805, 206: 1806, 207: 1807,
}
FLAT_TABLE_FIELDS = {0: 22, 1: 21, 2: 24, 3: 23, 14: 19, 15: 20}


def _eligible(cells, atbs):
    if any(cells[column].strip() and atbs.get(index) not in typed_value(cells[column], 4)
           for column, index in ((9, 33), (10, 42))):
        return False
    if cells[33].strip():
        return False
    minimum_level = parse_int(cells[11].strip() or "0")
    sex = cells[13].strip()
    return atbs.get(1, 0) >= minimum_level and (not sex or atbs.get(32) == parse_int(sex))


def move_saved_equipment(tables, save, source, destination):
    units, capacities = read_player_inventory(save)
    atbs = read_player_attributes(save)
    if atbs.get(7, 1) <= 0:
        return None
    source_box = source // ITEM_POSITION_STRIDE
    from_equipment = source_box == EQUIP_BOX
    boxes = {EQUIP_BOX} if from_equipment else BAG_BOXES
    if not inventory_cell_exists(source, capacities, boxes):
        return None
    source_unit, = inventory_units_at(units, source)
    if source_unit is None:
        return None
    items = tables.manager.table(ITEM_TABLE)
    _, template, _, _, _, _, count = ITEM_FIELDS.unpack_from(source_unit)
    source_cells = items.row(template).cells
    suit_position = ORDINARY_SLOTS.get(parse_int(source_cells[2]))
    if suit_position is None or count != 1 or source_unit[20] & 0xF0:
        return None
    if from_equipment:
        if suit_position != source or not inventory_cell_exists(destination, capacities, BAG_BOXES):
            return None
    else:
        if destination == EQUIP_BOX:
            destination = suit_position
        if (destination != suit_position or not inventory_cell_exists(destination, capacities, {EQUIP_BOX})
                or not _eligible(source_cells, atbs)):
            return None
    target_unit, = inventory_units_at(units, destination)
    equipped_cells = source_cells
    if target_unit is not None:
        _, target_template, _, _, _, _, target_count = ITEM_FIELDS.unpack_from(target_unit)
        target_cells = items.row(target_template).cells
        target_slot = ORDINARY_SLOTS.get(parse_int(target_cells[2]))
        if target_slot != suit_position or target_count != 1 or target_unit[20] & 0xF0:
            return None
        if from_equipment and not _eligible(target_cells, atbs):
            return None
        if from_equipment:
            equipped_cells = target_cells

    updates = inventory_swap_units(source, destination, source_unit, target_unit)
    packets = [encode_inventory_move(source, destination)]
    if not from_equipment or target_unit is not None:
        index = 1 if from_equipment else 0
        equipped = updates[index]
        if not equipped[20] & 8 and parse_int(equipped_cells[42].strip() or "0") == 1:
            updates[index] = equipped[:20] + bytes([equipped[20] | 8]) + equipped[21:]
            position = source if from_equipment else destination
            packets.append(struct.pack("<BBBHBI", 0x71, 0xCC, 6, position, 5, 1))
    return update_player_item_units(save, updates), packets


def flat_equipment_attributes(tables, save):
    items = tables.manager.table(ITEM_TABLE)
    result = dict.fromkeys(FLAT_TABLE_FIELDS, 0)
    for item in read_player_items(save).values():
        if item["box"] != EQUIP_BOX or not item["wear"]:
            continue
        try:
            cells = items.row(item["template_id"]).cells
        except KeyError:
            continue
        if ORDINARY_SLOTS.get(parse_int(cells[2])) != item["position_code"] or item["position_code"] > 1810:
            continue
        for index, column in FLAT_TABLE_FIELDS.items():
            result[index] += parse_int(cells[column].strip() or "0")
    return result
