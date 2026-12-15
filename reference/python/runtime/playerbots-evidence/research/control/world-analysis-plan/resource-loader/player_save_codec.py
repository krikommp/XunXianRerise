"""Encode, decode, and resolve landing for version-11 player save streams."""

import hashlib
from itertools import groupby
import math
import struct


PINNED_SCHEMA_SHA256 = "1eed10df22142c93d0141e77c4680b0579d2929f6607bf7b7a93238c46f38912"
HEADER = bytes.fromhex("000b000b00")
SAFE_SCALARS = {
    1: ("last_pos_x", "f"),
    2: ("last_pos_y", "f"),
    3: ("last_pos_z", "f"),
    9: ("total_play_time", "I"),
    26: ("last_leave_time", "I"),
    28: ("scene_id", "H"),
    30: ("dead_area_id", "H"),
    36: ("gzs_index", "B"),
}
IDENTITY_FIELDS = {4: "only_id", 5: "account_id"}
SAFE_ATBS = frozenset({0, 1, 42, 58, 59})
SUMMON_AUTO_PROPERTY = 86
SUMMON_AUTO_CAPACITY = 26
DWORD_FLAG_PROPERTY = 19
DWORD_FLAG_CAPACITY = 256
BYTE_FLAG_PROPERTY = 17
BYTE_FLAG_CAPACITY = 512
BIT_FLAG_PROPERTY = 15
BIT_FLAG_CAPACITY = 1024
QUEST_FLAG_PROPERTY = 11
QUEST_FLAG_BYTE_CAPACITY = 3200
QUEST_LIST_PROPERTY = 77
QUEST_UNIT = struct.Struct("<BBHQ4H")
ITEM_LIST_PROPERTY = 74
SKILL_LIST_PROPERTY = 75
SKILL_UNIT = struct.Struct("<HHBB")
SHORTCUT_KIND_PROPERTY = 22
SHORTCUT_ACTION_PROPERTY = 23
SHORTCUT_ARRAYS = {SHORTCUT_KIND_PROPERTY: "B", SHORTCUT_ACTION_PROPERTY: "H"}
# Scalar fields and the attribute array in the captured GMS character-list record.
CHARACTER_PREVIEW_FIELDS = frozenset({1, 2, 3, 4, 5, 7, 10, 28, 36, 37, 39})
ITEM_POSITION_STRIDE = 200
ITEM_FIELDS = struct.Struct("<xBHQ4H")
LOCATION_PROPERTIES = (1, 2, 3, 28, 36)
LIMIT = 16 * 1024 * 1024
SCHEMA_FIELDS = {
    0: (0, 0), 1: (1, 4), 2: (1, 4), 3: (1, 4), 4: (1, 8), 5: (1, 8), 6: (2, 0), 7: (3, 0), 8: (1, 4), 9: (1, 4),
    10: (4, 4), 11: (4, 1), 12: (4, 1), 13: (4, 1), 14: (4, 1), 15: (4, 1), 16: (4, 1), 17: (4, 1), 18: (4, 2),
    19: (4, 4), 20: (4, 8), 21: (4, 1), 22: (4, 1), 23: (4, 2), 24: (4, 4), 25: (4, 2), 26: (1, 4), 27: (1, 4),
    28: (1, 2), 29: (1, 2), 30: (1, 2), 31: (1, 2), 32: (1, 2), 33: (1, 2), 34: (1, 2), 35: (1, 2), 36: (1, 1),
    37: (1, 1), 38: (1, 1), 39: (1, 1), 40: (1, 1), 41: (1, 1), 42: (1, 1), 43: (1, 4), 44: (1, 4), 45: (1, 4),
    46: (1, 4), 47: (1, 4), 48: (2, 0), 49: (2, 0), 50: (4, 4), 51: (1, 1), 52: (1, 1), 53: (1, 1), 54: (1, 1),
    55: (1, 1), 56: (1, 2), 57: (3, 0), 58: (3, 0), 59: (3, 0), 60: (3, 0), 61: (3, 0), 62: (3, 0), 63: (1, 8),
    64: (1, 8), 65: (1, 1), 66: (1, 1), 67: (3, 0), 68: (3, 0), 69: (4, 4), 70: (1, 1), 71: (4, 2), 72: (4, 2),
    73: (0, 0), 74: (5, 140), 75: (5, 6), 76: (5, 204), 77: (5, 20), 78: (5, 8), 79: (5, 12), 80: (5, 6),
    81: (5, 12), 82: (5, 16), 83: (5, 12), 84: (5, 6), 85: (5, 76), 86: (4, 2), 87: (1, 1), 88: (2, 0), 89: (1, 1),
    90: (1, 1), 91: (5, 12), 92: (5, 24),
}


class PlayerSaveError(ValueError):
    def __init__(self, code, detail=None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code


def _need(ok, code):
    if not ok:
        raise PlayerSaveError(code)


def _encode_varuint(value):
    _need(type(value) is int and 0 <= value < (1 << 30), "VARUINT_OUT_OF_RANGE")
    for width in range(1, 5):
        if value < (1 << (8 * width - 2)):
            return ((value << 2) | (width - 1)).to_bytes(width, "little")
    raise PlayerSaveError("VARUINT_OUT_OF_RANGE")


def _encode_scalar(index, fmt, value):
    return struct.pack("<BH" + fmt, 1, index, value)


def _encode_array(cells, *, property_id=10, fmt="i"):
    record = bytearray(struct.pack("<BH", 32, property_id))
    cursor = -1
    for _, group in groupby(enumerate(sorted(cells)), key=lambda item: item[1] - item[0]):
        run = [cell for _, cell in group]
        count = len(run)
        record.append(0x22 if count == 1 else 0x23)
        record.extend(_encode_varuint(run[0] - cursor))
        if count > 1:
            record.extend(_encode_varuint(count))
        record.extend(struct.pack(f"<{count}{fmt}", *(cells[cell] for cell in run)))
        cursor = run[-1] + 1
    record.append(0x21)
    return bytes(record)


def encode_player_save(*, only_id=None, account_id=None, character_name=None, scene_id=None, gzs_index=None,
                       position_xyz=None, total_play_time=None, last_leave_time=None, safe_atbs=None):
    chunks = [HEADER]
    if position_xyz is not None:
        _need(isinstance(position_xyz, (list, tuple)) and len(position_xyz) == 3, "INVALID_POSITION_XYZ")
        for axis_index, axis in enumerate(position_xyz, 1):
            _need(type(axis) in (int, float) and math.isfinite(axis), "NONFINITE_POSITION")
            chunks.append(_encode_scalar(axis_index, "f", float(axis)))
    if only_id is not None:
        _need(type(only_id) is int and 0 <= only_id < 2**64, "INVALID_UINT64")
        chunks.append(_encode_scalar(4, "Q", only_id))
    if account_id is not None:
        _need(type(account_id) is int and 0 <= account_id < 2**64, "INVALID_UINT64")
        chunks.append(_encode_scalar(5, "Q", account_id))
    if character_name is not None:
        _need(type(character_name) is str and character_name and "\0" not in character_name, "INVALID_CHARACTER_NAME")
        raw_name = character_name.encode("gbk")
        chunks.append(struct.pack("<BH", 1, 7) + _encode_varuint(len(raw_name)) + raw_name)
    if total_play_time is not None:
        _need(type(total_play_time) is int and 0 <= total_play_time < 2**32, "INVALID_UINT32")
        chunks.append(_encode_scalar(9, "I", total_play_time))
    if safe_atbs is not None:
        _need(isinstance(safe_atbs, dict), "INVALID_ATBS")
        if safe_atbs:
            for cell, value in safe_atbs.items():
                _need(type(cell) is int and cell in SAFE_ATBS, "UNSAFE_ATB_CELL")
                _need(type(value) is int and -(2**31) <= value < 2**31, "INVALID_INT32")
            chunks.append(_encode_array(safe_atbs))
    if last_leave_time is not None:
        _need(type(last_leave_time) is int and 0 <= last_leave_time < 2**32, "INVALID_UINT32")
        chunks.append(_encode_scalar(26, "I", last_leave_time))
    if scene_id is not None:
        _need(type(scene_id) is int and 0 <= scene_id < 2**16, "INVALID_UINT16")
        chunks.append(_encode_scalar(28, "H", scene_id))
    if gzs_index is not None:
        _need(type(gzs_index) is int and 0 <= gzs_index < 2**8, "INVALID_UINT8")
        chunks.append(_encode_scalar(36, "B", gzs_index))
    chunks.append(b"\xff")
    return b"".join(chunks)


def decode_player_save(blob, *, include_character_name=False, frame_bounded=False):
    return _decode_player_save(blob, include_character_name=include_character_name, frame_bounded=frame_bounded)


def read_player_attributes(blob):
    """Return the explicitly saved cells from the common player attribute array."""
    cells = {}
    _decode_player_save(blob, player_atbs=cells)
    return cells


def read_player_dword_flags(blob):
    flags = {}
    _decode_player_save(blob, dword_flags=flags)
    return flags


def read_player_byte_flags(blob, *, frame_bounded=False):
    flags = {}
    _decode_player_save(blob, byte_flags=flags, frame_bounded=frame_bounded)
    return flags


def read_player_bit_flags(blob):
    cells = {}
    _decode_player_save(blob, bit_flags=cells)
    return {cell * 8 + bit for cell, value in cells.items() for bit in range(8) if value & (1 << bit)}


def update_player_bit_flags(blob, updates):
    cells = {}
    _decode_player_save(blob, bit_flags=cells)
    changed = {}
    for index, enabled in updates.items():
        _need(type(index) is int and 0 <= index < BIT_FLAG_CAPACITY, "BIT_FLAG_INDEX")
        cell, bit = divmod(index, 8)
        mask = 1 << bit
        value = changed.get(cell, cells.get(cell, 0))
        changed[cell] = value | mask if enabled else value & ~mask
    changed = {cell: value for cell, value in changed.items() if value != cells.get(cell, 0)}
    if not changed:
        return blob
    updated = blob[:-1] + _encode_array(changed, property_id=BIT_FLAG_PROPERTY, fmt="B") + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def _quest_flag_cell(blob, quest_id):
    _need(type(quest_id) is int and 0 <= quest_id < QUEST_FLAG_BYTE_CAPACITY * 4, "QUEST_FLAG_INDEX")
    flags = {}
    _decode_player_save(blob, quest_flags=flags)
    index, position = divmod(quest_id, 4)
    return index, position * 2, flags.get(index, 0)


def read_player_quest_status(blob, quest_id):
    _, shift, value = _quest_flag_cell(blob, quest_id)
    return value >> shift & 3


def update_player_quest_status(blob, quest_id, status):
    _need(type(status) is int and 0 <= status < 4, "QUEST_FLAG_STATUS")
    index, shift, value = _quest_flag_cell(blob, quest_id)
    new_value = (value & ~(3 << shift)) | (status << shift)
    if new_value == value:
        return blob
    return blob[:-1] + _encode_array({index: new_value}, property_id=QUEST_FLAG_PROPERTY, fmt="B") + b"\xff"


def read_player_quest_units(blob):
    """Return active task records by quest key in SQuestUnit field order."""
    units = {}
    _decode_player_save(blob, quest_units=units)
    return units


def read_player_skills(blob, *, frame_bounded=False):
    skills = {}
    _decode_player_save(blob, player_skills=skills, frame_bounded=frame_bounded)
    return skills


def grant_player_skills(blob, skill_ids, *, ranks=None):
    old = read_player_skills(blob)
    new = tuple(skill_id for skill_id in dict.fromkeys(skill_ids) if skill_id not in old)
    _need(all(type(key) is int and 0 < key <= 65535 for key in new), "SKILL_ID")
    if not new:
        return blob, new
    group = struct.pack("<BH", 0x10, SKILL_LIST_PROPERTY)
    for key in new:
        rank = 1 if ranks is None else ranks[key]
        _need(type(rank) is int and 1 <= rank <= 255, "SKILL_RANK")
        group += b"\x13" + SKILL_UNIT.pack(1, key, rank, 0)
    updated = blob[:-1] + group + b"\x11\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated, new


def read_soldier_auto(blob, kind):
    """GetIndexBySummonType allocates two consecutive uint16 slots per straw type."""
    _need(kind in (20, 21, 22), "SUMMON_TYPE")
    cells = {}
    _decode_player_save(blob, summon_auto=cells)
    base = (kind - 20) * 2
    return [cells.get(base, 0), cells.get(base + 1, 0)]


def update_soldier_auto(blob, kind, slots):
    _need(kind in (20, 21, 22), "SUMMON_TYPE")
    _need(len(slots) == 2 and all(type(s) is int and 0 <= s <= 65535 for s in slots), "SUMMON_SKILL")
    cells, spans = {}, []
    _decode_player_save(blob, summon_auto=cells, summon_spans=spans)
    start = (kind - 20) * 2
    if all(cells.get(start + i, 0) == slot for i, slot in enumerate(slots)):
        return blob
    cells.update(enumerate(slots, start))
    # Rebuild only property 86, preserving unrelated slots and every other record.
    result = bytearray()
    cursor = 0
    for offset, end in spans:
        result.extend(blob[cursor:offset])
        cursor = end
    result.extend(blob[cursor:-1])
    result.extend(_encode_array(cells, property_id=SUMMON_AUTO_PROPERTY, fmt="H"))
    result.append(0xff)
    _need(len(result) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return bytes(result)


def read_player_shortcut_properties(blob, *, frame_bounded=False):
    """Keep explicit empty arrays distinct from archives that predate shortcut support."""
    shortcuts = {}
    _decode_player_save(blob, shortcuts=shortcuts, frame_bounded=frame_bounded)
    return shortcuts


def seed_player_shortcuts(blob, entries):
    if not entries or read_player_shortcut_properties(blob):
        return blob, False
    kinds, actions = {}, {}
    for slot, kind, action in entries:
        _need(0 <= slot <= 65535 and slot not in kinds and kind in (1, 2)
              and 0 < action <= 65535, "INVALID_SHORTCUT")
        kinds[slot], actions[slot] = kind, action
    return (blob[:-1] + _encode_array(kinds, property_id=SHORTCUT_KIND_PROPERTY, fmt="B")
            + _encode_array(actions, property_id=SHORTCUT_ACTION_PROPERTY, fmt="H") + b"\xff"), True


def read_player_items(blob, *, frame_bounded=False):
    """Read the surviving property-74 items by their persistent item identifier."""
    units = {}
    _decode_player_save(blob, player_items=units, frame_bounded=frame_bounded)
    items = {}
    for item_id, unit in units.items():
        reserve, template_id, _, position, wear, max_wear, quantity = ITEM_FIELDS.unpack_from(unit)
        box, slot = divmod(position, ITEM_POSITION_STRIDE)
        packed_flags = unit[20]
        items[item_id] = {
            "template_id": template_id, "position_code": position, "box": box, "slot": slot,
            "quantity": quantity, "wear": wear, "max_wear": max_wear, "reserve": reserve,
            "info_color": packed_flags & 7, "bound": bool(packed_flags & 8),
            "pack": packed_flags >> 4,
        }
    return items


def read_player_inventory(blob):
    units, capacities = {}, {}
    _decode_player_save(blob, player_items=units, byte_flags=capacities)
    return units, capacities


def update_player_item_units(blob, updates, *, added=(), removed=()):
    width = SCHEMA_FIELDS[ITEM_LIST_PROPERTY][1]
    _need(all(len(unit) == width for unit in (*updates, *added)), "ITEM_UNIT_LENGTH")
    group = struct.pack("<BH", 0x10, ITEM_LIST_PROPERTY)
    group += b"".join(b"\x12" + unit for unit in updates)
    group += b"".join(b"\x13" + unit for unit in added)
    group += b"".join(struct.pack("<BQ", 0x14, item_id) for item_id in removed)
    updated = blob[:-1] + group + b"\x11\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def seed_player_inventory(blob, units, box_capacities):
    _need(not read_player_items(blob), "FIRST_LOGIN_INVENTORY_ALREADY_PRESENT")
    _need(all(len(unit) == SCHEMA_FIELDS[ITEM_LIST_PROPERTY][1] for unit in units), "ITEM_UNIT_LENGTH")
    _need(all(type(box) is int and 1 <= box <= 10 and type(cells) is int and 0 <= cells <= ITEM_POSITION_STRIDE
              for box, cells in box_capacities.items()), "INITIAL_BOX_CAPACITY")
    group = struct.pack("<BH", 0x10, ITEM_LIST_PROPERTY)
    group += b"".join(b"\x13" + unit for unit in units) + b"\x11"
    box_flags = _encode_array(box_capacities, property_id=BYTE_FLAG_PROPERTY, fmt="B")
    updated = blob[:-1] + box_flags + group + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def append_player_quest_unit(blob, quest_id, only_id, timeout):
    _need(type(quest_id) is int and 0 < quest_id < QUEST_FLAG_BYTE_CAPACITY * 4, "QUEST_FLAG_INDEX")
    _need(type(only_id) is int and 0 < only_id < 2**64, "INVALID_UINT64")
    _need(type(timeout) is int and 0 <= timeout < 256, "INVALID_UINT8")
    units = read_player_quest_units(blob)
    _need(quest_id not in units, "QUEST_ALREADY_ACTIVE")
    _need(all(unit[3] != only_id for unit in units.values()), "QUEST_DUPLICATE_ONLY_ID")
    unit = QUEST_UNIT.pack(0, timeout, quest_id, only_id, 0, 0, 0, 0)
    record = struct.pack("<BHB", 0x10, QUEST_LIST_PROPERTY, 0x13) + unit + b"\x11"
    updated = blob[:-1] + record + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def update_quest_progress(blob, quest_id, slot, value):
    _need(0 <= slot < 4 and 0 <= value <= 65535, "QUEST_PROGRESS")
    unit = list(read_player_quest_units(blob)[quest_id])
    unit[4 + slot] = value
    record = struct.pack("<BHB", 0x10, QUEST_LIST_PROPERTY, 0x12) + QUEST_UNIT.pack(*unit) + b"\x11"
    updated = blob[:-1] + record + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def remove_player_quest_unit(blob, quest_id):
    _need(quest_id in read_player_quest_units(blob), "QUEST_NOT_ACTIVE")
    record = struct.pack("<BHBHB", 0x10, QUEST_LIST_PROPERTY, 0x14, quest_id, 0x11)
    updated = blob[:-1] + record + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def update_player_attribute(blob, index, value):
    return update_player_attributes(blob, {index: value})


def update_player_attributes(blob, updates):
    for index, value in updates.items():
        _need(type(index) is int and 0 <= index < 96, "ATB_CAPACITY")
        _need(type(value) is int and -(2**31) <= value < 2**31, "INVALID_INT32")
    current = read_player_attributes(blob)
    delta = {index: value for index, value in updates.items() if current.get(index, 0) != value}
    if not delta:
        return blob
    updated = blob[:-1] + _encode_array(delta) + b"\xff"
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LENGTH")
    return updated


def update_player_dword_flags(blob, updates):
    """Append changed flag cells without rewriting unrelated AUTO records."""
    current = read_player_dword_flags(blob)
    for slot, value in updates.items():
        _need(type(slot) is int and 0 <= slot < DWORD_FLAG_CAPACITY, "DWORD_FLAG_INDEX")
        _need(type(value) is int and 0 <= value < 2**32, "INVALID_UINT32")
    delta = {slot: value for slot, value in updates.items() if current.get(slot, 0) != value}
    if not delta:
        return blob
    return blob[:-1] + _encode_array(delta, property_id=DWORD_FLAG_PROPERTY, fmt="I") + b"\xff"


def _decode_player_save(blob, location_offsets=None, *, include_character_name=False,
                        lobby_atbs=None, lobby_records=None, player_atbs=None, dword_flags=None, quest_flags=None,
                        quest_units=None, player_items=None, frame_bounded=False, byte_flags=None, bit_flags=None,
                        player_skills=None, shortcuts=None, summon_auto=None, summon_spans=None):
    _need(isinstance(blob, bytes) and 5 <= len(blob) <= LIMIT and blob[:5] == HEADER, "PLAYER_STREAM_HEADER")
    pos = 5
    records = []
    scalars = {}
    atbs = {}
    identity = {}
    clears = []
    terminated = False
    steps = 0
    excluded_preview_start = None

    def take(n):
        nonlocal pos
        _need(type(n) is int and 0 <= n <= LIMIT and pos + n <= len(blob), "PLAYER_STREAM_TRUNCATED")
        at = pos
        pos += n
        return at

    def vint():
        _need(pos < len(blob), "VARUINT_TRUNCATED")
        n = (blob[pos] & 3) + 1
        at = take(n)
        value = int.from_bytes(blob[at:at + n], "little") >> 2
        _need(n == 1 or value >= (1 << (8 * (n - 1) - 2)), "NONCANONICAL_VARUINT")
        return value

    def record_step():
        nonlocal steps
        steps += 1
        _need(steps <= 1_000_000, "OPERATION_LIMIT")

    while pos < len(blob):
        if excluded_preview_start is not None:
            lobby_records.append((excluded_preview_start, pos, b""))
            excluded_preview_start = None
        record_start = pos
        record_step()
        tag = blob[take(1)]
        if tag == 255:
            _need(pos == len(blob), "TRAILING_STREAM_BYTES")
            terminated = True
            break
        at = take(2)
        idx = struct.unpack_from("<H", blob, at)[0]
        _need(idx in SCHEMA_FIELDS, "UNKNOWN_PLAYER_PROPERTY")
        kind, width = SCHEMA_FIELDS[idx]
        if lobby_atbs is not None and idx not in CHARACTER_PREVIEW_FIELDS:
            excluded_preview_start = record_start
        records.append({"index": idx, "tag": tag})
        if tag == 2:
            clears.append(idx)
            if idx == SUMMON_AUTO_PROPERTY and summon_auto is not None:
                summon_auto.clear()
                if summon_spans is not None:
                    summon_spans.append((record_start, pos))
            if shortcuts is not None and idx in SHORTCUT_ARRAYS:
                shortcuts[idx] = {}
            if idx == DWORD_FLAG_PROPERTY and dword_flags is not None:
                dword_flags.clear()
            if idx == BYTE_FLAG_PROPERTY and byte_flags is not None:
                byte_flags.clear()
            if idx == BIT_FLAG_PROPERTY and bit_flags is not None:
                bit_flags.clear()
            if idx == QUEST_FLAG_PROPERTY and quest_flags is not None:
                quest_flags.clear()
            if idx == QUEST_LIST_PROPERTY and quest_units is not None:
                quest_units.clear()
            if idx == SKILL_LIST_PROPERTY and player_skills is not None:
                player_skills.clear()
            if idx == ITEM_LIST_PROPERTY and player_items is not None:
                player_items.clear()
                if lobby_records is not None:
                    lobby_records.append((record_start, pos, b""))
            if idx == 10:
                atbs.clear()
                if player_atbs is not None:
                    player_atbs.clear()
                if lobby_atbs is not None:
                    lobby_atbs[:] = [0] * 96
                    lobby_records.append((record_start, pos, None))
            if idx in SAFE_SCALARS:
                scalars.pop(SAFE_SCALARS[idx][0], None)
            if idx in IDENTITY_FIELDS:
                identity.pop(IDENTITY_FIELDS[idx], None)
            if idx == 7 and include_character_name:
                scalars.pop("character_name", None)
            if location_offsets is not None:
                location_offsets.pop(idx, None)
            continue
        if tag == 1:
            _need(kind in (1, 2, 3), "SCALAR_KIND_MISMATCH")
            n = width if kind == 1 else vint()
            at = take(n)
            if idx == 7 and (include_character_name or lobby_records is not None):
                name = blob[at : at + n].decode("gbk")
                if include_character_name:
                    scalars["character_name"] = name
                if lobby_records is not None:
                    raw_name = name.encode("utf-8")
                    replacement = struct.pack("<BH", 1, 7) + _encode_varuint(len(raw_name)) + raw_name
                    lobby_records.append((record_start, pos, replacement))
            if idx in SAFE_SCALARS:
                name, fmt = SAFE_SCALARS[idx]
                _need(n == struct.calcsize("<" + fmt), "SCALAR_WIDTH")
                value = struct.unpack_from("<" + fmt, blob, at)[0]
                _need(not isinstance(value, float) or math.isfinite(value), "NONFINITE_POSITION")
                scalars[name] = value
                if location_offsets is not None and (idx in LOCATION_PROPERTIES or idx == 30):
                    location_offsets[idx] = at
            if idx in IDENTITY_FIELDS:
                _need(n == 8, "SCALAR_WIDTH")
                identity[IDENTITY_FIELDS[idx]] = struct.unpack_from("<Q", blob, at)[0]
            continue
        if tag == 32:
            _need(kind == 4 and width in (1, 2, 4, 8), "ARRAY_KIND_MISMATCH")
            cursor = -1
            shortcut_cells = (shortcuts.setdefault(idx, {}) if shortcuts is not None and idx in SHORTCUT_ARRAYS
                              else None)
            sparse_atbs = {} if idx == 10 and lobby_records is not None and lobby_atbs is None else None
            while True:
                record_step()
                sub = blob[take(1)]
                if sub == 33:
                    break
                _need(sub in (34, 35), "ARRAY_OPERATION")
                start = cursor + vint()
                count = 1 if sub == 34 else vint()
                _need(0 <= start and 0 < count <= 1_000_000 and start + count <= 1_000_000, "ARRAY_RANGE")
                if idx == 10:
                    _need(start + count <= 96, "ATB_CAPACITY")
                at = take(count * width)
                if idx == SUMMON_AUTO_PROPERTY and summon_auto is not None:
                    _need(start + count <= SUMMON_AUTO_CAPACITY, "SUMMON_AUTO_CAPACITY")
                    summon_auto.update(enumerate(struct.unpack_from(f"<{count}H", blob, at), start))
                if shortcut_cells is not None:
                    values = struct.unpack_from(f"<{count}{SHORTCUT_ARRAYS[idx]}", blob, at)
                    shortcut_cells.update(enumerate(values, start))
                if idx == 10:
                    if player_atbs is not None:
                        player_atbs.update(enumerate(struct.unpack_from(f"<{count}i", blob, at), start))
                    if lobby_atbs is not None:
                        lobby_atbs[start : start + count] = struct.unpack_from(f"<{count}i", blob, at)
                    if sparse_atbs is not None:
                        values = struct.unpack_from(f"<{count}i", blob, at)
                        sparse_atbs.update(enumerate(values, start))
                    for cell in sorted(SAFE_ATBS):
                        if start <= cell < start + count:
                            atbs[str(cell)] = struct.unpack_from("<i", blob, at + 4 * (cell - start))[0]
                if idx == DWORD_FLAG_PROPERTY and dword_flags is not None:
                    _need(start + count <= DWORD_FLAG_CAPACITY, "DWORD_FLAG_CAPACITY")
                    dword_flags.update(enumerate(struct.unpack_from(f"<{count}I", blob, at), start))
                if idx == BYTE_FLAG_PROPERTY and byte_flags is not None:
                    _need(start + count <= BYTE_FLAG_CAPACITY, "BYTE_FLAG_CAPACITY")
                    byte_flags.update(enumerate(blob[at:at + count], start))
                if idx == BIT_FLAG_PROPERTY and bit_flags is not None:
                    _need(start + count <= BIT_FLAG_CAPACITY // 8, "BIT_FLAG_CAPACITY")
                    bit_flags.update(enumerate(blob[at:at + count], start))
                if idx == QUEST_FLAG_PROPERTY and quest_flags is not None:
                    _need(start + count <= QUEST_FLAG_BYTE_CAPACITY, "QUEST_FLAG_CAPACITY")
                    quest_flags.update(enumerate(blob[at:at + count], start))
                cursor = start + count
            if idx == SUMMON_AUTO_PROPERTY and summon_spans is not None:
                summon_spans.append((record_start, pos))
            if idx == 10 and lobby_atbs is not None:
                lobby_records.append((record_start, pos, None))
            if sparse_atbs is not None:
                lobby_records.append((record_start, pos, _encode_array(sparse_atbs)))
            continue
        if tag == 16:
            _need(kind == 5 and width > 0, "LIST_KIND_MISMATCH")
            key_width = 8 if width in (24, 76, 140, 204) else 2
            while True:
                record_step()
                sub = blob[take(1)]
                if sub == 17:
                    break
                _need(sub in (18, 19, 20), "LIST_OPERATION")
                at = take(key_width if sub == 20 else width)
                if idx == QUEST_LIST_PROPERTY and quest_units is not None:
                    if sub == 20:
                        quest_units.pop(struct.unpack_from("<H", blob, at)[0], None)
                    else:
                        unit = QUEST_UNIT.unpack_from(blob, at)
                        quest_units[unit[2]] = unit
                if idx == SKILL_LIST_PROPERTY and player_skills is not None:
                    if sub == 20:
                        player_skills.pop(struct.unpack_from("<H", blob, at)[0], None)
                    else:
                        _, skill_id, level, _ = SKILL_UNIT.unpack_from(blob, at)
                        player_skills[skill_id] = level
                if idx == ITEM_LIST_PROPERTY and player_items is not None:
                    if sub == 20:
                        player_items.pop(struct.unpack_from("<Q", blob, at)[0], None)
                    else:
                        item_id, = struct.unpack_from("<Q", blob, at + 4)
                        player_items[item_id] = blob[at:at + width]
            if idx == ITEM_LIST_PROPERTY and player_items is not None and lobby_records is not None:
                lobby_records.append((record_start, pos, b""))
            continue
        raise PlayerSaveError("UNKNOWN_PLAYER_TAG")

    _need(terminated or frame_bounded, "MISSING_TERMINAL_FF")
    return {
        "schema_sha256": PINNED_SCHEMA_SHA256,
        "stream_bytes": len(blob),
        "stream_sha256": hashlib.sha256(blob).hexdigest(),
        "version11_header": True,
        "terminal_ff": terminated,
        "record_count": len(records),
        "cleared_properties": clears,
        "safe_fields": scalars,
        "identity": identity,
        "safe_atbs": atbs,
    }


def player_save_for_client(blob, *, full_attributes=False, snapshot_items=False):
    """Write frame-bounded AUTO for the lobby preview or the world load."""
    cells = [0] * 96 if full_attributes else None
    items = {} if snapshot_items and not full_attributes else None
    spans = []
    _decode_player_save(blob, lobby_atbs=cells, lobby_records=spans, player_items=items)
    dense = None
    if cells is not None:
        dense = _encode_array(dict(enumerate(cells)))
    result = bytearray()
    offset = 0
    wrote_atbs = False
    for start, end, replacement in spans:
        result += blob[offset:start]
        if replacement is not None:
            result += replacement
        elif not wrote_atbs:
            result += dense
            wrote_atbs = True
        offset = end
    result += blob[offset:-1]
    if dense is not None and not wrote_atbs:
        result += dense
    if snapshot_items and items:
        result += struct.pack("<BH", 0x10, ITEM_LIST_PROPERTY)
        for unit in items.values():
            # Native AddModify sets status 1. CopyFrom copies fields and leaves the alignment bytes alone.
            result += b"\x13\x01" + unit[1:21] + bytes(3) + unit[24:]
        result += b"\x11"
    return bytes(result)


def set_dead_area(blob, area_id):
    """AUTO_SPlayerData+0x290 is the uint16 dead-area property, not attribute 30."""
    _need(type(area_id) is int and 0 <= area_id <= 65535, "INVALID_DEAD_AREA")
    offsets = {}
    _decode_player_save(blob, offsets)
    if 30 in offsets:
        start = offsets[30]
        return blob[:start] + struct.pack("<H", area_id) + blob[start + 2:]
    if not area_id:
        return blob
    _need(len(blob) + 5 <= LIMIT, "PLAYER_STREAM_LIMIT")
    return blob[:-1] + _encode_scalar(30, "H", area_id) + b"\xff"


def relocate_player_save(blob, *, scene_id, gzs_index, position_xyz):
    """Replace effective location scalars while retaining unrelated AUTO bytes."""
    offsets = {}
    _decode_player_save(blob, offsets)
    location = encode_player_save(scene_id=scene_id, gzs_index=gzs_index, position_xyz=position_xyz)
    _need(scene_id is not None and gzs_index is not None and position_xyz is not None, "LOCATION_FIELDS_REQUIRED")
    updated = bytearray(blob[:-1])
    cursor = len(HEADER)
    for idx in LOCATION_PROPERTIES:
        width = SCHEMA_FIELDS[idx][1]
        stop = cursor + 3 + width
        if idx in offsets:
            updated[offsets[idx]:offsets[idx] + width] = location[cursor + 3:stop]
        else:
            updated.extend(location[cursor:stop])
        cursor = stop
    updated.append(255)
    _need(len(updated) <= LIMIT, "PLAYER_STREAM_LIMIT")
    return bytes(updated)


def _sample_height(snapshot, scene_id, x, z):
    scene = snapshot.scenes.get(scene_id)
    if scene is None:
        return None, "scene_not_ready"
    terrain = scene.components.get("height")
    if terrain is None:
        return None, "scene_not_ready"
    if not (0 <= x < 4096 and 0 <= z < 4096):
        return None, "position_out_of_bounds"
    try:
        x_f, z_f = float(x), float(z)
        sample = x_f.is_integer() and z_f.is_integer()
        height = terrain.sample(int(x_f), int(z_f)) if sample else terrain.height(x_f, z_f)
    except (LookupError, ValueError):
        return None, "position_out_of_bounds"
    return height, None


def resolve_player_landing(snapshot, decoded, *, fallback_scene_id=None, fallback_xyz=None):
    fields = decoded["safe_fields"]
    saved_scene_id = fields.get("scene_id")
    x, y, z = fields.get("last_pos_x"), fields.get("last_pos_y"), fields.get("last_pos_z")
    saved_xyz = [x, y, z] if None not in (x, y, z) else None
    if saved_scene_id is None or saved_xyz is None:
        reason = "position_or_scene_missing"
    else:
        height, reason = _sample_height(snapshot, saved_scene_id, x, z)
        if reason is None:
            return {
                "status": "restored_saved_position",
                "scene_id": saved_scene_id,
                "xyz": saved_xyz,
                "terrain_height": height,
                "reason": None,
            }
    if fallback_scene_id is not None and fallback_xyz is not None and len(fallback_xyz) == 3:
        fb_x, fb_y, fb_z = fallback_xyz
        fb_height, fb_err = _sample_height(snapshot, fallback_scene_id, fb_x, fb_z)
        if fb_err is None:
            return {
                "status": "fallback_safe_point",
                "scene_id": fallback_scene_id,
                "xyz": [float(fb_x), float(fb_y), float(fb_z)],
                "terrain_height": fb_height,
                "reason": reason,
                "rejected_saved": {"scene_id": saved_scene_id, "xyz": saved_xyz},
            }
    return {"status": "landing_unavailable", "reason": reason}
