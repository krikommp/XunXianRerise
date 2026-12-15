"""Encode world-entry messages for the isolated client pilot."""

import math
import struct

from player_save_codec import HEADER
from skill_runtime import world_heading


PLAYER_ATTRIBUTE_TABLE = 22


def encode_player_attribute(index, value):
    return struct.pack("<BBHi", 0x71, 0xB6, index, value)


def encode_player_bit_flag(index, enabled):
    return struct.pack("<BBBHB", 0x71, 0xB7, 5, index, enabled)


def encode_equipment_appearance(object_auto_id, slot, model):
    return struct.pack("<BBHBH", 0x71, 0x89, object_auto_id, slot << 1, model)


def encode_idle_movement(object_auto_id, params):
    if params is None:
        return struct.pack("<BBHB14x", 0x71, 0x85, object_auto_id, 0x20)
    return struct.pack("<BB6H", 0x71, 0x9E, object_auto_id, *params)


def encode_fight_status(object_auto_id, active):
    return struct.pack("<BBHBH12x", 0x71, 0x85, object_auto_id, 1, int(active))


def encode_sword_state(object_auto_id, state, *, remove, duration=-1, tip=0):
    group, serial = state
    if remove:
        return struct.pack("<BBHBHH", 0x71, 0x8F, object_auto_id, 1, group, serial)
    return struct.pack("<BBHBHHQii", 0x71, 0x8F, object_auto_id, 0, group, serial, 0, duration, tip)


def encode_skill_start(actor, skill, target, method, seed, yaw, x, z, navigation):
    return struct.pack("<BBHHHBIHffQ", 0x71, 0x88, actor, skill, target, method, seed, yaw, x, z, navigation)


def encode_target_skill_start(actor, skill, target, method, seed, yaw):
    # SSTC_CHA_USESKILL with a nonzero skill is an object cast, even
    # though an explicit stop uses the same opcode with empty fields.
    return struct.pack("<BBHHHBIH", 0x71, 0x87, actor, skill, target, method, seed, yaw)


def encode_skill_stop(actor, seed, yaw):
    return struct.pack("<BBH5xIH", 0x71, 0x87, actor, seed, yaw)


def encode_player_dword_flag(index, value):
    return struct.pack("<BBBHI", 0x71, 0xB7, 0x14, index, value)


def encode_quest_status(quest_id, status):
    return struct.pack("<BBBHB", 0x71, 0xB7, 4, quest_id, status)


def encode_quest_added(quest_id, timeout):
    return struct.pack("<BBBHB", 0x71, 0xCB, 7, quest_id, timeout)


def encode_scene_ui(command, args):
    return struct.pack("<BBBHHH52x", 0x71, 0xBA, command, *args)


def encode_scene_text(talk_id, value, *, message_type=9):
    return struct.pack("<BBBBBiBi", 0x71, 0xFF, message_type, 2, 1, talk_id, 1, value)


def encode_load_data(player_data, *, mode, flag, value, frame_bounded=False):
    if not player_data.startswith(HEADER) or (not frame_bounded and not player_data.endswith(b"\xff")):
        raise ValueError("world entry requires an AUTO player data stream")
    return struct.pack("<BBBBBi", 0x71, 0xC9, 0, mode, flag, value) + player_data


def encode_scene_init(*, scene_id, scene_auto_id, object_auto_id, x, z, game_time):
    if not math.isfinite(x) or not math.isfinite(z):
        raise ValueError("scene init coordinates must be finite")
    return struct.pack("<BBBHHHffI", 0x71, 0xCA, 0, scene_id, scene_auto_id, object_auto_id, x, z, game_time)


def encode_player_create(*, object_auto_id, model, level, career, xyz, nav_id, only_id, name, equipment=(0,) * 8,
                         move_method=1):
    """Create the standing player using the original B4 field layout."""
    raw_name = name.encode("gbk")
    if not 1 <= len(raw_name) <= 31 or b"\0" in raw_name:
        raise ValueError("player create requires a GBK name of at most 31 bytes")
    body = _standing_character(object_auto_id, model, level, xyz, nav_id, raw_name)
    body[5] = 1  # player, yaw zero
    # SSTC_CHA_CREATE packs base and temporary movement in the low/high nibbles.
    body[7] = move_method
    struct.pack_into("<Q", body, 0x24, only_id)
    struct.pack_into("<8H", body, 0x4C, *equipment)
    body[0x5C] = career
    return b"\x71" + body


def _standing_character(object_auto_id, model, level, xyz, nav_id, raw_name):
    body = bytearray(111)
    struct.pack_into("<BHH", body, 0, 0xB4, object_auto_id, model)
    body[8] = level
    # Three seven-bit status ratios. The dead and leave flags remain clear.
    body[9:12] = (100 | 100 << 7 | 100 << 14).to_bytes(3, "little")
    struct.pack_into("<fffQ", body, 12, *xyz, nav_id)
    body[0x2C:0x2C + len(raw_name)] = raw_name
    body[0x6E] = 100
    return body


def encode_npc_create(obj, *, health_ratio=100):
    """Preview a stationary NPC from its registered first-refresh placement."""
    x, z = obj["position_xz"]
    name = obj["npc_name"].encode("gb18030").split(b"\0", 1)[0][:31]
    # The client resolves the NPC template to its appearance locally.
    # Stock client treats 35407 as a talkable quest prop. Keep the server
    # stats but use the confirmed hostile sentry for client target selection.
    template = obj.get("practice_template", 25124) if obj.get("training_dummy") else obj["template_id"]
    body = _standing_character(obj["object_id"], template, obj["npc_level"] & 0xFF,
                               (x, obj["ground_height"], z), int(obj["navigation_id"], 16), name)
    struct.pack_into("<H", body, 5, (obj["portal_yaw"] or 0) << 1)
    body[7] = obj.get("move_method", 0)
    mana_ratio = obj.get("npc_initial_mana_ratio", 100)
    body[9:12] = (health_ratio | mana_ratio << 7).to_bytes(3, "little")
    body[0x6E] = 0
    return b"\x71" + body


def encode_npc_title(actor, title):
    # SSTC_CHA_TITLE has a 64-byte, NUL-terminated character buffer.
    raw = title.encode("gb18030").split(b"\0", 1)[0]
    if len(raw) > 63:
        raw = raw[:63].decode("gb18030", errors="ignore").encode("gb18030")
    return struct.pack("<BBH64s", 0x71, 0x9D, actor, raw)


def encode_character_create_followup(object_auto_id):
    """Encode the final base-character flag in the post-create sequence."""
    return struct.pack("<BBHBHHHII", 0x71, 0x85, object_auto_id, 0x22, 0, 0, 0, 0, 0)


def encode_character_out_of_sight(object_auto_id):
    return struct.pack("<BBHB", 0x71, 0x80, object_auto_id, 2)


def encode_still_create(obj):
    return struct.pack("<BBHHffQBHIf", 0x71, 0xBC, obj["object_id"], obj["template_id"],
                       *obj["position_xz"], int(obj["navigation_id"], 16), obj.get("state", 0),
                       obj.get("portal_yaw") or 0, 0, 0.0)


def encode_still_out_of_sight(object_auto_id):
    return struct.pack("<BBBHB", 0x71, 0xD0, 0, object_auto_id, 2)
