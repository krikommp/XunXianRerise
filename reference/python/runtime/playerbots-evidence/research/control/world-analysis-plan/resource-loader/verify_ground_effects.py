"""Offline check of ground skill destinations against local client tables and scene 133."""

import argparse
import json
from pathlib import Path
import re
import struct
import tarfile
from types import SimpleNamespace

from build_ground_effect_client import method_catalogue
from build_practice_icons import catalogue
from gateway_world_entry import encode_skill_start
from combat_units import GROUND_SKILLS
from refresh_marker_navigation import resolve_refresh_marker, skill_ground_point
from scene_resources import TerrainHeight, decode_dnm, decode_drt


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def client_effects(client):
    pack, members = method_catalogue(client / "mb.dpk")

    def table(name, key=1):
        rows = pack.extract(members[f"skill/{name}.txt"]).decode("gb18030").splitlines()
        return {int(p[key]): p for line in rows if len(p := line.split("\t")) > key and p[key].isdigit()}

    units = {**table("methodunit_data"), **table("methodunit_data1")}
    events = {}
    talents = table("talent_list")
    for prefix, family in ((3, "yx"), (4, "fs"), (5, "fzs")):
        keys = [k for k in (3020, *GROUND_SKILLS) if k // 1000 == prefix]
        groups = table("skill_data_" + family)
        methods = table("method_data_" + family)
        triggers = table("trigger_" + family, 0)
        for key in keys:
            check((groups[key][23] == "3") == (key in GROUND_SKILLS), ("aim type", key))
            launches = []
            for method in groups[key][2].split("*"):
                for trigger in filter(None, methods[int(method)][2].split("*")):
                    row = triggers[int(trigger)]
                    if row[2] not in ("10002", "30010", "20018"):
                        continue
                    if key == 3020:
                        if row[3] != "27":
                            continue
                    elif key == 5043:
                        # The ground aim is the projectile destination, not its creation point.
                        if row[2] != "10002" or row[7] != "1":
                            continue
                    elif row[7] != "4":
                        continue
                    unit = int(row[4])
                    ids = [unit] if unit >= 0 else map(int, talents[-unit - 10000][29].split("*"))
                    for resolved in ids:
                        launches.append((int(method), int(trigger), int(row[2]), int(row[3]), resolved))
            events[key] = launches
    expected = {3020: {(20018, 3107), (30010, 3108), (20018, 1813), (30010, 208)},
                3061: {(10002, 1790)}, 4010: {(10002, 503), (10002, 6693)},
                4012: {(30010, 6523), (10002, 505)}, 3101: {(10002, 6916)},
                4037: {(10002, 66), (10002, 6692), (10002, 6846)}, 4078: {(10002, 6758)},
                4102: {(10002, 3461)}, 5017: {(10002, 138)}, 5018: {(10002, 139)},
                5019: {(10002, 140)}, 5043: {(10002, 849), (10002, 1026)},
                5049: {(10002, 446)}, 5078: {(10002, 3495)}}
    check(events.keys() == expected.keys(), ("unverified ground skills", events.keys() ^ expected.keys()))
    for key, launches in events.items():
        check({(kind, unit) for _, _, kind, _, unit in launches} == expected[key], (key, launches))

    files = {}
    missing = {}
    # Report known gaps in the supplied client separately from packet errors.
    unavailable = {446: "gfx/texture/ts_yxianbian_002_h.dds", 3461: "gfx/gfx/jn_schenfeng_002.gfx",
                   6758: "gfx/mgx/jn_zjufengshu_002.mgx", 6916: "gfx/gfx/jn_zhuixuan_002.gfx"}
    with catalogue(client / "resource.dpk") as (resource, paths):
        for unit in sorted({i for entries in expected.values() for kind, i in entries if kind != 20018}):
            name = "gfx/" + re.sub(r"\\+", "/", units[unit][7].lower())
            if name.startswith("gfx/gfx/mgx/"):
                name = name.replace("gfx/gfx/", "gfx/", 1)
            pending = [name]
            visited = set()
            while pending:
                member = pending.pop()
                if member in visited:
                    continue
                visited.add(member)
                if member not in paths:
                    check(member == unavailable.get(unit), ("missing dependency", unit, member))
                    missing[unit] = member
                    continue
                payload = resource.extract(paths[member])
                check(payload, member)
                if payload.startswith(b"\xff\xfe"):
                    pending.extend(r.replace("\\", "/") for r in re.findall(
                        r'\$\(res\)[\\/]([^"<>]+)', payload.decode("utf-16").lower()))
            files[unit] = (name, len(visited))
    return {"events": events, "resources": files, "missing": missing}


def destinations(archive):
    with tarfile.open(archive, "r:*") as scene:
        suffix = "fb_buzhoushan09/area/02020.dnm"
        root, = [p[:-len("02020.dnm")] for p in scene.getnames() if p.endswith(suffix)]
        parts = {"area/" + name: read(scene.extractfile(root + name).read()) for name, read in (
            ("02020.dnm", decode_dnm), ("recttree.drt", decode_drt), ("height.float", TerrainHeight))}
    nav = SimpleNamespace(components=parts, requests=["area/02020.dnm"])
    origin = (660.3244, 348.6788, 472.793)
    report = {}
    for key in GROUND_SKILLS:
        x, z, face = (661.883, 471.796, 21) if key == 3061 else (668., 472., 260)
        raw = (x, 0., z)
        before = resolve_refresh_marker(nav, {"distance": 0}, {"position": raw, "yaw_raw": "0"})
        old = int(before["navigation_id"], 16)
        check(old == 0xa1400000000000ac and before["terrain_height_at_portal_xz"] == 0, before)
        target = 0x2220000000000000 | face
        for hint in (0, old, target, target + 1000):
            point, area = skill_ground_point(nav, raw, hint, origin)
            check(area == target and 348 < point[1] < 349, (key, hint, point, area))
            packet = encode_skill_start(94, key, 0, 0, 17, 0, point[0], point[2], area)
            check(packet[1] == 0x88 and packet[15:] == struct.pack("<ffQ", x, z, target), packet.hex())
        report[key] = {"rectangle": hex(old), "platform": hex(target), "height": point[1]}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", type=Path)
    parser.add_argument("scene", type=Path)
    args = parser.parse_args()
    print(json.dumps({**client_effects(args.client), "points": destinations(args.scene)}, indent=2))
