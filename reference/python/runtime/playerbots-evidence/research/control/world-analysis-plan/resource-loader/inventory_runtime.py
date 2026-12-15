"""Apply original-client whole-stack moves between ordinary bag cells."""

import struct

from player_save_codec import ITEM_FIELDS, ITEM_POSITION_STRIDE, read_player_inventory, update_player_item_units


BAG_BOXES = frozenset({1, 4, 5})


def _set_item_field(unit, offset, value):
    changed = bytearray(unit)
    struct.pack_into("<H", changed, offset, value)
    return bytes(changed)


def inventory_cell_exists(position, capacities, boxes):
    box, cell = divmod(position, ITEM_POSITION_STRIDE)
    return box in boxes and cell < capacities.get(box, 0)


def inventory_units_at(units, *positions):
    found = {}
    for unit in units.values():
        position, = struct.unpack_from("<H", unit, 12)
        if position in positions:
            if position in found:
                raise ValueError("multiple items occupy the same inventory cell")
            found[position] = unit
    return tuple(found.get(position) for position in positions)


def inventory_swap_units(source, destination, source_unit, target_unit):
    updates = [_set_item_field(source_unit, 12, destination)]
    if target_unit is not None:
        updates.append(_set_item_field(target_unit, 12, source))
    return updates


def encode_inventory_move(source, destination):
    return struct.pack("<BBBHH", 0x71, 0xCC, 3, source, destination)


def move_saved_inventory(blob, source, destination, quantity, stack_limit):
    if source == destination:
        return None
    units, box_capacities = read_player_inventory(blob)
    if not all(inventory_cell_exists(position, box_capacities, BAG_BOXES) for position in (source, destination)):
        return None
    try:
        source_unit, target_unit = inventory_units_at(units, source, destination)
    except ValueError:
        return None
    if source_unit is None:
        return None

    _, template, source_id, _, _, _, source_count = ITEM_FIELDS.unpack_from(source_unit)
    if source_count == 0 or 0 < quantity < source_count:
        return None
    if target_unit is not None:
        _, target_template, _, _, _, _, target_count = ITEM_FIELDS.unpack_from(target_unit)
        if target_template == template:
            transferred = min(source_count, stack_limit(template) - target_count)
            if transferred > 0:
                new_target_count = target_count + transferred
                updates = [_set_item_field(target_unit, 18, new_target_count)]
                packets = [struct.pack("<BBBHH", 0x71, 0xCC, 2, destination, new_target_count)]
                remaining = source_count - transferred
                removed = ()
                if remaining:
                    updates.append(_set_item_field(source_unit, 18, remaining))
                    packets.append(struct.pack("<BBBHH", 0x71, 0xCC, 2, source, remaining))
                else:
                    removed = (source_id,)
                    packets.append(struct.pack("<BBBH", 0x71, 0xCC, 1, source))
                return update_player_item_units(blob, updates, removed=removed), packets

    updates = inventory_swap_units(source, destination, source_unit, target_unit)
    return update_player_item_units(blob, updates), [encode_inventory_move(source, destination)]
