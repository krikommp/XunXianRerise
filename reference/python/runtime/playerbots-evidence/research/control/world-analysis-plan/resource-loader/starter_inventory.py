"""Project the configured first-login item grants and their starting positions."""

import secrets
import struct

from gateway_world_entry import encode_player_bit_flag, encode_scene_ui
from item_categories import ITEM_TABLE
from player_save_codec import (
    ITEM_POSITION_STRIDE, grant_player_skills, read_player_attributes, read_player_skills,
    seed_player_inventory, seed_player_shortcuts, update_player_attributes, update_player_bit_flags,
)
from read_table import parse_int, typed_value


BOX_TABLE = 39
MODEL_TABLE = 141
CAREER_TABLE = 153
STARTER_TABLES = (BOX_TABLE, ITEM_TABLE, MODEL_TABLE, CAREER_TABLE)
EQUIPMENT_SLOTS = {
    100: 1810, 101: 1811, 102: 1812, 203: 1803, 300: 1815, 303: 1816,
    305: 1817, 306: 1818, 307: 1819,
}
BAG_EQUIPMENT = 401
PACK_SLOTS = (1820, 1821)
AVATAR_TOGGLES = {298: 1815, 299: 1816, 300: 1819, 301: 1804}
STARTER_ITEM = struct.Struct("<BBHQ4HB3xI112x")


def encode_item_add(unit):
    return b"\x71\xcc\x00" + unit[1:4] + unit[12:21] + unit[24:136]


def initial_player_attributes(model, career, career_id):
    """Project native InitAtb for a new player before equipment and status bonuses."""
    model_fields = {32: 3, 1: 4, 3: 5, 4: 6, 5: 7, 6: 8, 12: 9, 14: 11, 15: 12,
                    16: 13, 17: 15, 18: 16, 19: 17, 20: 18, 21: 19, 35: 20, 75: 21}
    attrs = {index: parse_int(model.cells[column].strip() or "0") for index, column in model_fields.items()}
    for index, column in ((3, 2), (4, 3), (5, 4), (6, 5)):
        attrs[index] += parse_int(career.cells[column].strip() or "0")
    attrs[33] = parse_int(career.cells[16].strip() or "0")
    for index, column in ((12, 6), (14, 8), (15, 9), (16, 10)):
        attrs[index] += parse_int(career.cells[column].strip() or "0")
    if career_id == 10:
        attrs[26] = parse_int(model.cells[14].strip() or "0") + parse_int(career.cells[11].strip() or "0")
        attrs[25] = attrs[26]
    else:
        attrs[13] = parse_int(model.cells[10].strip() or "0") + parse_int(career.cells[7].strip() or "0")
        attrs[8] = 0 if attrs[33] == 2 else 10 * attrs[5] + attrs[13]

    attrs[7] = 10 * attrs[4] + attrs[12]
    attrs[10] = int(attrs[6] / 2) + attrs[15]
    attrs.update({52: 1, 54: 0, 55: 0})
    return attrs


def configured_item_ids(table, row, column):
    types = table.column_types
    if column >= len(types):
        return []
    if types[column] != 4:
        raise ValueError(f"table {table.registration.table_id} column {column} is not an integer array")
    raw = row.cells[column].strip() if column < len(row.cells) else ""
    ids = typed_value(raw, 4) if raw else []
    if any(type(item_id) is not int or item_id <= 0 for item_id in ids):
        raise ValueError(f"invalid starter item at {row.path}:{row.line}, column {column}")
    return ids


def configured_shortcuts(career):
    raw = career.cells[14].strip()
    values = typed_value(raw, 4) if raw else []
    if len(values) % 3:
        raise ValueError(f"incomplete shortcut configuration at {career.path}:{career.line}")
    return list(zip(values[::3], values[1::3], values[2::3]))


def initialize_shortcuts(tables, blob):
    learned = read_player_skills(blob)
    if not learned:
        return blob, []
    career = tables.manager.table(CAREER_TABLE).row(read_player_attributes(blob)[42])
    entries = configured_shortcuts(career)
    if any(kind == 2 and action not in learned for _, kind, action in entries):
        return blob, []
    updated, seeded = seed_player_shortcuts(blob, entries)
    return updated, [encode_scene_ui(0x13, entry) for entry in entries] if seeded else []


def starter_inventory_plan(tables, model_id, career_id, *, weapon=None):
    config = tables.manager
    models = config.table(MODEL_TABLE)
    careers = config.table(CAREER_TABLE)
    boxes = config.table(BOX_TABLE)
    item_templates = config.table(ITEM_TABLE)
    model = models.row(model_id)
    career = careers.row(career_id)
    limits = {box: parse_int(boxes.row(box).cells[3]) for box in range(1, 11)}
    initial_limits = limits.copy()
    if not 0 <= limits[1] <= ITEM_POSITION_STRIDE:
        raise ValueError("invalid initial backpack size")

    grants = []
    occupied = set()
    sources = (
        (CAREER_TABLE, career, 12, configured_item_ids(careers, career, 12)),
        (MODEL_TABLE, model, 24, configured_item_ids(models, model, 24)),
    )
    for table_id, row, column, item_ids in sources:
        for template_id in item_ids:
            template = item_templates.row(template_id)
            category = parse_int(template.cells[2])
            if category == 100 and weapon is not None:
                template_id = weapon
                template = item_templates.row(template_id)
                if parse_int(template.cells[2]) != category:
                    raise ValueError("expected a weapon for the practice loadout")
            durability = parse_int(template.cells[18].strip() or "0")
            binding = parse_int(template.cells[42].strip() or "0")
            timer = template.cells[40].strip()
            if timer and parse_int(timer) < 0:
                raise ValueError(f"fixed calendar item expiry is unsupported for starter item {template_id}")
            bag_position = next((ITEM_POSITION_STRIDE + cell for cell in range(limits[1])
                                 if ITEM_POSITION_STRIDE + cell not in occupied), None)
            if bag_position is None:
                raise ValueError("starter items exceed the initial backpack capacity")
            position = EQUIPMENT_SLOTS.get(category, bag_position)
            expanded_box = None
            if category == BAG_EQUIPMENT:
                capacity = 6 * parse_int(template.cells[7])
                if not 0 < capacity <= ITEM_POSITION_STRIDE:
                    raise ValueError(f"unsupported bag capacity for item {template_id}")
                candidates = [slot for slot, box in zip(PACK_SLOTS, (4, 5)) if limits[box] <= capacity]
                position = next((slot for slot in candidates if slot not in occupied), None)
                if position is None or position in occupied:
                    raise ValueError(f"unsupported starter bag placement for item {template_id}")
                expanded_box = 4 + PACK_SLOTS.index(position)
                limits[expanded_box] = capacity
            elif position == bag_position and (100 <= category <= 401 or 7100 <= category < 7300):
                raise ValueError(f"unresolved starter equipment category {category} for item {template_id}")
            if position in occupied:
                raise ValueError(f"starter equipment slot collision at {position}")
            occupied.add(position)
            grants.append({
                "template_id": template_id, "name": template.cells[1], "quantity": 1,
                "grant_position": bag_position, "final_position": position, "wear": durability,
                "max_wear": durability, "bound": binding == 2,
                "timed": bool(template.cells[39].strip() or timer), "expanded_box": expanded_box,
                "source": {"table": table_id, "path": row.path, "line": row.line, "column": column},
            })
    attributes = initial_player_attributes(model, career, career_id)
    return {"model": model_id, "career": career_id, "level": attributes[1], "initial_attributes": attributes,
            "initial_skills": configured_item_ids(careers, career, 13),
            "initial_shortcuts": configured_shortcuts(career),
            "initial_box_capacities": initial_limits, "box_capacities_1_to_10": limits, "grants": grants}


def initialize_starter_inventory(tables, blob, now, *, weapon=None, preset_skills=False):
    """Generate grants once for a level-zero save and return its new record and entry messages."""
    atbs = read_player_attributes(blob)
    if atbs.get(1, 0) != 0:
        return None
    plan = starter_inventory_plan(tables, atbs[0], atbs[42], weapon=weapon)
    if not 0 < plan["level"] < 256:
        raise ValueError("initial level is outside the supported player range")
    blob, learned = grant_player_skills(blob, () if preset_skills else plan["initial_skills"])
    packets = [encode_scene_ui(0x0D, (skill_id, 1, 0)) for skill_id in learned]
    blob, shortcut_packets = initialize_shortcuts(tables, blob)
    packets.extend(shortcut_packets)
    packets.extend(encode_player_bit_flag(flag, True) for flag in AVATAR_TOGGLES)
    packets.extend(struct.pack("<BBBHB", 0x71, 0xB7, 7, box, cells)
                   for box, cells in plan["initial_box_capacities"].items() if cells)
    item_ids = {0}
    records = []
    for grant in plan["grants"]:
        item_id = secrets.randbits(64)
        while item_id in item_ids:
            item_id = secrets.randbits(64)
        item_ids.add(item_id)
        template_id = grant["template_id"]
        initial, final = grant["grant_position"], grant["final_position"]
        quantity = grant["quantity"]
        flags = 8 if grant["bound"] else 0
        starter_time = now if grant["timed"] else 0
        unit = STARTER_ITEM.pack(1, 0, template_id, item_id, initial, grant["wear"],
                                 grant["max_wear"], quantity, flags, starter_time)
        packets.extend((encode_item_add(unit),
                        struct.pack("<BBBHHB", 0x71, 0xCC, 4, template_id, quantity, 1)))
        if initial != final:
            packets.append(struct.pack("<BBBHH", 0x71, 0xCC, 3, initial, final))
        box = grant["expanded_box"]
        if box is not None:
            packets.append(struct.pack("<BBBHB", 0x71, 0xB7, 7, box, plan["box_capacities_1_to_10"][box]))
        records.append(unit[:12] + struct.pack("<H", final) + unit[14:])
    blob = seed_player_inventory(blob, records, plan["box_capacities_1_to_10"])
    blob = update_player_bit_flags(blob, dict.fromkeys(AVATAR_TOGGLES, True))
    return update_player_attributes(blob, plan["initial_attributes"]), packets
