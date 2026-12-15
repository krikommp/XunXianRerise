"""Build fresh, isolated practice roles from the configured career tables."""

import argparse
import json
from pathlib import Path
import shutil
import time

from configured_world import open_configured_world
from world_data import TableSet
from field_combat import PRACTICE_SPAWN
from player_save_codec import (
    encode_player_save, read_player_attributes, read_player_items,
    read_player_shortcut_properties, read_player_skills, grant_player_skills, seed_player_shortcuts,
    update_player_attributes,
)
from starter_inventory import STARTER_TABLES, initialize_starter_inventory, configured_shortcuts
from read_table import typed_value
from build_resource_app import build
from training_roster import training_weapon
from equipment_runtime import flat_equipment_attributes


IDENTITY = {"only_id": 90001, "account_id": 7001}
# Approach from the south. The east approach puts the level-four sentry
# inside the lucky sword finisher's area as soon as the player stops.
SPAWN = (2473.24, 3.5846, 1278.98)
CAREERS = ("罗刹", "金刚", "驭剑", "奇门", "控火", "掌电", "天君", "幽冥", "乘风", "乾坤")


def practice_tables(archive, training=False):
    mount, _ = open_configured_world(archive, ("mb",), service="world")
    with mount as resources:
        return TableSet.load(resources, "mb", (22, *STARTER_TABLES, *((32, 211, 181, 184, 187, 190, 193) if training else ())))


def training_skills(manager, career, level):
    profession = manager.table(153).row(career)
    skills = dict.fromkeys(typed_value(profession.cells[13], 4), 1)
    skills[42] = 1
    upgrades = {}
    for row in manager.table(211).records:
        r = row.cells
        if r[4] != str(career):
            continue
        rank = sum(required <= level for required in typed_value(r[6], 4)[:int(r[3])])
        if rank:
            skills[int(r[1])] = rank
            # Table 211 column 10 replaces the previous summon/control entry.
            # Keep named Xuan variants alongside their ordinary skills.
            if career in (4, 7) and r[10] and "玄" not in r[0]:
                upgrades[int(r[10])] = int(r[1])
    for previous in upgrades:
        skills.pop(previous, None)
    slots = configured_shortcuts(profession)
    for i, (slot, kind, key) in enumerate(slots):
        if kind == 2:
            while key in upgrades:
                key = upgrades[key]
            slots[i] = slot, kind, key
    slots.extend(((1, 2, 15), (2, 2, 42)))
    if career == 3:
        slots.extend((slot, 2, key) for slot, key in enumerate((3008, 3006, 3016, 3059, 3018, 3051), 11))
    if career == 10:
        slots.append((11, 2, 3098))
    # Keep the native starter bindings and place testable actions first.
    priority = {
        1: (2017, 2037, 2043, 2056), 2: (2030, 2009, 2004, 2006, 2032, 2033, 2034, 2005, 2011),
        4: (3093, 3092, 3052, 3002, 3004, 3021, 3061, 3118, 3119, 3033, 3034, 3029, 3054, 3071, 3063, 3064, 3065, 3076, 3123, 3069, 3090, 3022, 3003, 3083), 5: (4018, 4030, 4033),
        6: (4002, 4009, 4010, 4012, 4061), 7: (5021, 5032, 5047, 5074, 5075, 5034, 5048, 5053),
        8: (5002, 5003, 5004, 5008, 5046, 5067), 9: (4072, 4078), 10: (3101, 3113),
    }
    assigned = {action for _, kind, action in slots if kind == 2}
    used = {slot for slot, _, _ in slots}
    free = (i for i in (*range(11, 20), *range(3, 10), *range(22, 40)) if i not in used)
    ordered = dict.fromkeys((*priority.get(career, ()), *skills))
    remaining = (k for k in ordered if k in skills and k not in assigned)
    slots.extend((slot, 2, key) for slot, key in zip(free, remaining))
    return skills, slots


def training_stats(tables, blob, level):
    manager = tables.manager
    attrs = read_player_attributes(blob)
    first = 7 + 6 * (attrs[33] - 1)
    # Practice projection only. No automatic allocation of bonus points.
    for key in range(1, level):
        row = manager.table(32).row(key).cells
        for col, index in enumerate((3, 4, 6, 5, 12, 13), first):
            attrs[index] = attrs.get(index, 0) + int(row[col] or 0)
    attrs[1] = level
    attrs[7] = 10 * (attrs[4] + flat_equipment_attributes(tables, blob)[1]) + attrs[12]
    if attrs[33] == 2 or attrs[42] == 10:
        attrs[13] = 0
    else:
        attrs[8] = 10 * attrs[5] + attrs[13]
    attrs[10] = attrs[6] // 2 + attrs[15]
    return update_player_attributes(blob, attrs)


def practice_role(tables, career, scene_id=80, *, training=False):
    name = CAREERS[career - 1] + "陪练"
    spawn = PRACTICE_SPAWN if scene_id == 133 else SPAWN
    fresh = encode_player_save(**IDENTITY, character_name=name, scene_id=scene_id, gzs_index=1, position_xyz=spawn,
                               safe_atbs={0: 57, 1: 0, 42: career, 58: 1, 59: 1})
    level = 100 if training else 1
    if training:
        ranks, slots = training_skills(tables.manager, career, level)
        fresh, _ = grant_player_skills(fresh, ranks, ranks=ranks)
        fresh, _ = seed_player_shortcuts(fresh, slots)
    blob, _ = initialize_starter_inventory(tables, fresh, int(time.time()),
                                           weapon=training_weapon(career) if training else None, preset_skills=training)
    if training:
        blob = training_stats(tables, blob, level)
        if read_player_skills(blob) != ranks:
            raise ValueError("incomplete practice skill list")
    attrs = read_player_attributes(blob)
    skills = sorted(read_player_skills(blob))
    if not (attrs[1] == level and attrs[7] > 0 and attrs[42] == career and skills
            and read_player_items(blob) and read_player_shortcut_properties(blob)):
        raise ValueError(f"incomplete practice role {career}")
    info = {"career": career, "name": name, "skills": skills, "hp": attrs[7], "level": level}
    if training:
        items = {item["position_code"]: item["template_id"] for item in read_player_items(blob).values()}
        info["equipment"] = [items[slot] for slot in (1810, 1811, 1803, 1815, 1816)]
        info["gear_names"] = [tables.manager.table(41).row(key).cells[1] for key in info["equipment"]]
    return blob, info


def create_roster(tables, directory, scene_id=80, *, training=False):
    directory.mkdir(parents=True, exist_ok=False)
    roster = []
    for career in range(1, len(CAREERS) + 1):
        blob, info = practice_role(tables, career, scene_id, training=training)
        saves = directory / str(career) / "saves"
        saves.mkdir(parents=True)
        (saves / "90001.v11.bin").write_bytes(blob)
        roster.append(info)
    (directory / "roles.json").write_text(json.dumps(roster, ensure_ascii=False, indent=2), encoding="utf-8")
    return roster


def practice_method_slots(manager, roster, client_pack):
    """Match method IDs across versions. Store only changed jump destinations."""
    from build_ground_effect_client import method_catalogue
    from trial_combat import GROUP_TABLE

    pack, members = method_catalogue(client_pack)
    learned = {key for role in roster for key in role["skills"]}
    changes = []
    for family, name in ((0, "cmn"), (2, "ls"), (3, "yx"), (4, "fs"), (5, "fzs")):
        rows = pack.extract(members[f"skill/skill_data_{name}.txt"]).decode("gb18030").splitlines()
        client = {int(cells[1]): cells[2] for line in rows
                  if len(cells := line.split("\t")) >= 3 and cells[1].isdigit()}
        for key in sorted(k for k in learned if k // 1000 == family and k in client):
            ids = typed_value(manager.table(GROUP_TABLE[family]).row(key).cells[2], 4)
            layout = typed_value(client[key], 4)
            for source, method in enumerate(ids):
                if source and layout.count(method) == 1 and layout.index(method) != source:
                    changes.append([key, source, method, layout.index(method)])
    return changes


def build_kit(archive, worker, directory, *, scene_id=80, training=False):
    if scene_id not in (80, 133):
        raise ValueError("unsupported practice scene")
    if training and scene_id != 133:
        raise ValueError("training requires Buzhoushan")
    tables = practice_tables(archive, training)
    directory.mkdir(parents=True, exist_ok=False)
    roster = create_roster(tables, directory / "roles", scene_id, training=training)
    if training:
        # Use the same adjacent client as switch_career.py. Standalone
        # protocol tests without a client keep the server layout.
        client_pack = directory.parent / "client-wendao95-bzs-01a268bf" / "mb.dpk"
        if client_pack.is_file():
            changes = practice_method_slots(tables.manager, roster, client_pack)
            (directory / "roles" / "method-slots.json").write_text(json.dumps(changes), encoding="utf-8")
    build(directory / "world.pyz")
    shutil.copyfile(archive, directory / ("buzhoushan.tar.gz" if scene_id == 133 else "field80.tar.gz"))
    shutil.copyfile(worker, directory / worker.name)
    for name in ("start_field_practice.py", "field-practice.md"):
        shutil.copyfile(Path(__file__).with_name(name), directory / name)
    if training:
        for name in ("switch_career.py", "boss_practice.py"):
            shutil.copyfile(Path(__file__).with_name(name), directory / name)
    config = {"spawn": PRACTICE_SPAWN if scene_id == 133 else SPAWN, "worker": worker.name, "scene_id": scene_id}
    config["training"] = training
    config["career_switch"] = training
    (directory / "practice.json").write_text(json.dumps(config), encoding="utf-8")
    return roster, tables.manager.table(22)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("directory", type=Path, help="new practice kit directory")
    parser.add_argument("--scene-id", type=int, choices=(80, 133), default=80)
    parser.add_argument("--training", action="store_true")
    args = parser.parse_args()
    roster, _ = build_kit(args.archive, args.worker, args.directory, scene_id=args.scene_id, training=args.training)
    print(json.dumps(roster, ensure_ascii=False))


if __name__ == "__main__":
    main()
