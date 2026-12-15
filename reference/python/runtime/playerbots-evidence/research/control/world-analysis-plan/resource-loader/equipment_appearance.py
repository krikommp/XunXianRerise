"""Project the eight native B4 player appearance values from saved equipment."""

from item_categories import ITEM_TABLE
from player_save_codec import read_player_bit_flags, read_player_items
from read_table import parse_int, typed_value
from starter_inventory import AVATAR_TOGGLES, MODEL_TABLE


# Native aEquipData maps the battle and avatar arrays to wire order.
BATTLE_POSITIONS = (1800, 1804, 1805, 1806, 1807, 1810, 1811, 1803)
AVATAR_FLAGS = {0: 298, 7: 299, 4: 300}


def player_equipment_appearance(tables, save, model_id):
    flags = read_player_bit_flags(save)
    equipped = {item["position_code"]: item["template_id"] for item in read_player_items(save).values()
                if item["box"] == 9 and (item["position_code"] > 1810 or item["wear"])}

    models = tables.manager.table(MODEL_TABLE)
    try:
        model = models.row(model_id)
    except KeyError:
        defaults = []
    else:
        defaults = typed_value(model.cells[2], 4) if model.cells[2].strip() else []
    items = tables.manager.table(ITEM_TABLE)
    appearance = []
    for index, battle_position in enumerate(BATTLE_POSITIONS):
        template = equipped.get(battle_position)
        flag = AVATAR_FLAGS.get(index)
        if flag in flags:
            template = equipped.get(AVATAR_TOGGLES[flag], template)
        if template is None:
            model_value = defaults[index] if index < len(defaults) else 0
        else:
            try:
                item = items.row(template)
            except KeyError:
                model_value = 0
            else:
                model_value = parse_int(item.cells[5].strip() or "0")
        appearance.append(model_value & 0xFFFF)
    return tuple(appearance)
