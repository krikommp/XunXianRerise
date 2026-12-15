"""Exercise a packaged practice gateway over loopback, including natural drops."""

import argparse
import json
from pathlib import Path
import struct
import tempfile
import time

from field_practice import IDENTITY, SPAWN, build_kit
from start_field_practice import prepare_run, publish_career_request
from field_combat import MONEY, PRACTICE_SPAWN, TRAINING_COUNTERS, TRAINING_STATIONS
from player_save_codec import (
    decode_player_save, read_player_attributes, read_player_items,
    read_player_shortcut_properties, read_player_skills,
)
from verify_original_client_entry import replay_entry, running_gateway, wire
from verify_resource_app import check


def is_damage(packet, target=None):
    # 0x91 also carries healing and the number of seconds resisted.
    return (len(packet) == 9 and packet[:2] == b"\x70\x91" and packet[8] in (5, 6, 19)
            and (target is None or struct.unpack_from("<H", packet, 2)[0] == target))


def enter(client, save, rules, *, training=False, training_stations=None, equipment=None):
    name = decode_player_save(save, include_character_name=True)["safe_fields"]["character_name"].encode()
    record = b"\x01\x07\x00" + wire.encode_vn2(len(name)) + name
    attrs = {i: value for i, value in read_player_attributes(save).items()
             if i in rules.by_key and i not in rules.ambiguous and int(rules.row(i).cells[2] or "0")}
    scene = decode_player_save(save)["safe_fields"]["scene_id"]
    xyz, _ = replay_entry(client, record, IDENTITY, attrs, read_player_items(save), scene_id=scene,
                          restored_skills=read_player_skills(save), expected_equipment=equipment,
                          restored_shortcuts=read_player_shortcut_properties(save))
    expected = PRACTICE_SPAWN if scene == 133 else SPAWN
    check(abs(xyz[0] - expected[0]) < .01 and abs(xyz[2] - expected[2]) < .01,
          ("wrong practice location", xyz, expected))
    if scene == 133:
        expected_npcs = {25124: (3, 662, 472), 25123: (4, 657, 471), 25133: (5, 665, 467)}
        templates = set(expected_npcs) | (set(TRAINING_COUNTERS.values()) if training else set())
        opponents = client.receive(len(expected_npcs) + (len(TRAINING_STATIONS) if training else 0), accept=lambda p: p[:2] == b"\x70\xb4" and
                                   struct.unpack_from("<H", p, 4)[0] in templates)
        if training:
            stations = {p[45:].split(b"\0", 1)[0].decode("gbk"): p for p in opponents if p[9] == 95}
            dummy = stations["练功木桩"]
            if training_stations is not None:
                training_stations.update(stations)
            check(len(stations) == len(TRAINING_STATIONS) and all(
                struct.unpack_from("<H", p, 4)[0] == TRAINING_COUNTERS.get(name, 25124)
                for name, p in stations.items()), "training station templates")
            for name, template, point in (("连击陪练", 9049, (655, 466)), ("击退陪练", 2298, (655, 474)),
                                          ("组合陪练", 7396, (655, 462))):
                packet = stations[name]
                check(struct.unpack_from("<H", packet, 4)[0] == template
                      and struct.unpack_from("<fff", packet, 13)[::2] == point, ("counter placement", name))
            check(struct.unpack_from("<fff", stations["反击陪练"], 13)[::2] == (655, 470), "counter site")
            check(struct.unpack_from("<fff", stations["驱散陪练"], 13)[::2] == (667, 464), "dispel site")
            group = [struct.unpack_from("<fff", p, 13)[::2] for name, p in stations.items() if name.startswith("群攻")]
            check(len(set(group)) == 7 and all((x - 668)**2 + (z - 472)**2 <= 1.25 for x, z in group), group)
            check(is_sentry(dummy) and struct.unpack_from("<fff", dummy, 13)[::2] == (659, 466)
                  and dummy[45:].startswith("练功木桩".encode("gbk")), "dummy must use hostile client template")
            opponents = [p for p in opponents if p[9] != 95]
        seen = {struct.unpack_from("<H", p, 4)[0]: (p[9], *struct.unpack_from("<fff", p, 13)[::2])
                for p in opponents}
        check(seen == expected_npcs, ("unexpected practice opponents", seen))
        if training:
            return xyz, dummy
        spawn, = [p for p in opponents if is_sentry(p)]
    else:
        spawn, = client.receive(1, accept=is_sentry)
    return xyz, spawn


def is_sentry(body):
    return body[:2] == b"\x70\xb4" and body[4:6] == struct.pack("<H", 25124)


def replay_revival(client, path, rules, *, leave=False):
    initial = path.read_bytes()
    xyz, spawn = enter(client, initial, rules)
    mountain = decode_player_save(initial)["safe_fields"]["scene_id"] == 133
    area, x, z = (243, 660.33, 463.841) if mountain else (2, 2411.43, 1292.02)
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 4001, target, *xyz, nav, 17),
                   0, route=wire.ROUTE_CURRENT_GZS)
    fatal, = client.receive(1, accept=lambda p: p[:2] == b"\x70\x80" and p[4] == 1, timeout=48)
    actor, = struct.unpack_from("<H", fatal, 2)
    dead = path.read_bytes()
    check(actor != target and decode_player_save(dead)["safe_fields"]["dead_area_id"] == area
          and read_player_attributes(dead)[7] == 0, "wrong player death area")
    if leave:
        client.request(wire.encode_world_return_to_selection(12), 0, route=wire.ROUTE_CURRENT_GZS)
        result, = client.receive(1, accept=lambda p: p[:2] not in (b"\x70\x85", b"\x70\x86", b"\x70\xbf"))
        check(wire.decode_gms_endgame_reply(result)["success"], "return to selection failed")
    else:
        client.request(bytes.fromhex("291b00000000000000"), 0, route=wire.ROUTE_CURRENT_GZS)
        move, = client.receive(1, accept=lambda p: p[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 6))
        client.receive(1, accept=lambda p: p == struct.pack("<BBHB14x", 0x70, 0x85, actor, 13))
    restored = path.read_bytes()
    saved = decode_player_save(restored)["safe_fields"]
    returned = tuple(saved["last_pos_" + axis] for axis in "xyz")
    check(saved["dead_area_id"] == 0 and (leave or returned == struct.unpack_from("<fff", move, 5))
          and abs(returned[0] - x) < .001 and abs(returned[2] - z) < .001, "wrong revival portal")
    before, after = map(read_player_attributes, (initial, restored))
    check(all(after[i] == before[i] // 5 for i in (7, 8, 10)) and after[34] == 1,
          ("saved recovery mismatch", before, after))
    if not leave:
        portal_nav, = struct.unpack_from("<Q", move, 17)
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 15, 0, *returned, portal_nav, 18),
                       0, route=wire.ROUTE_CURRENT_GZS)
        client.receive(1, accept=lambda p: p[:6] == struct.pack("<BBHH", 0x70, 0x88, actor, 15))
    return dict(death_area=area, leave=leave, returned=returned, hp=after[7], mana=after[8], stamina=after[10])


def replay_luosha_training(client, path, rules):
    xyz, spawn = enter(client, path.read_bytes(), rules, training=True)
    nav, = struct.unpack_from("<Q", spawn, 25)
    initial = []
    casts = []
    starts = []
    # Login/target traffic can precede construction of the player's UI.
    client.request(b"\x49\x00\x00", 0, route=wire.ROUTE_CURRENT_GZS)
    time.sleep(2)

    def receive_buff(p):
        if p[:2] == b"\x70\x88" and struct.unpack_from("<H", p, 4)[0] == 2025:
            starts.append(struct.unpack_from("<H", p, 2)[0])
        if p[:2] == b"\x70\x8f":
            if p[5:7] == struct.pack("<H", 16418):
                check(starts == [struct.unpack_from("<H", p, 2)[0]], "baseline outside first cast")
                initial.append(p)
            return p[4:7] == struct.pack("<BH", 0, 1548)
        return False

    for attempt in range(2):
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 2025, 0, *xyz, nav, 2025),
                       0, route=wire.ROUTE_CURRENT_GZS)
        added, = client.receive(1, accept=receive_buff, timeout=6)
        actor, = struct.unpack_from("<H", added, 2)
        slot, = struct.unpack_from("<H", added, 7)
        check(starts == [actor] * (attempt + 1) and len(initial) == 2, ("attribute baseline", starts, initial))
        baseline, = struct.unpack_from("<H", initial[0], 7)
        check(initial == [struct.pack("<BBHBHHQii", 0x70, 0x8F, actor, 0, 16418, baseline, 0, -2, 0),
                          struct.pack("<BBHBHH", 0x70, 0x8F, actor, 1, 16418, baseline)],
              ("wrong baseline", initial))
        check(added == struct.pack("<BBHBHHQii", 0x70, 0x8F, actor, 0, 1548, slot, 0, 600, 0),
              ("wrong attack buff", added))
        casts.append(slot)
        if not attempt:
            client.request(struct.pack("<BBH5x", 0x29, 0x23, slot), 0, route=wire.ROUTE_CURRENT_GZS)
            client.receive(1, accept=lambda p: p == struct.pack("<BBHBHH", 0x70, 0x8F, actor, 1, 1548, slot))
            time.sleep(3.2)
    check(len({baseline, *casts}) == 3, ("state serial reuse", baseline, casts))
    return {"baseline": baseline, "attack_buff_slots": casts}


def replay_fire_training(client, path, rules):
    stations = {}
    xyz, spawn = enter(client, path.read_bytes(), rules, training=True, training_stations=stations)
    nav, = struct.unpack_from("<Q", spawn, 25)
    client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 4028, 0, *xyz, nav, 4028),
                   0, route=wire.ROUTE_CURRENT_GZS)
    cover, = client.receive(1, accept=lambda p: p[1] == 0x8F and p[4:7] == struct.pack("<BH", 0, 6002))
    slot, = struct.unpack_from("<H", cover, 7)
    time.sleep(1.4)
    client.request(struct.pack("<BBH5x", 0x29, 0x23, slot), 0, route=wire.ROUTE_CURRENT_GZS)
    client.receive(1, accept=lambda p: p[1] == 0x8F and p[4:] == struct.pack("<BHH", 1, 6002, slot))
    group = {struct.unpack_from("<H", p, 2)[0] for name, p in stations.items() if name.startswith("群攻")}
    point = struct.unpack_from("<fffQ", stations["群攻·中"], 13)
    client.request(struct.pack("<BBHH2xfffQfffQI", 0x4A, 2, 4037, 0, *point, *xyz, nav, 4037),
                   0, route=wire.ROUTE_CURRENT_GZS)
    hits = client.receive(35, accept=lambda p: is_damage(p) and struct.unpack_from("<H", p, 2)[0] in group,
                          timeout=28)
    for index in range(0, 35, 5):
        check(len({struct.unpack_from("<H", p, 2)[0] for p in hits[index:index+5]}) == 5,
              ("duplicate dragon target", index))
    return {"removed_cover": slot, "dragon_hits": len(hits)}


def replay_soul_training(client, path, rules):
    xyz, spawn = enter(client, path.read_bytes(), rules, training=True)
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 5009, target, *xyz, nav, 5009),
                   0, route=wire.ROUTE_CURRENT_GZS)
    methods, direct = [], []

    def bleed(p):
        if p[1] == 0x88 and struct.unpack_from("<H", p, 4)[0] == 5009:
            methods.append(p[8])
        elif is_damage(p, target):
            direct.append(p[8])
        return p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 8110))

    client.receive(1, accept=bleed, timeout=7)
    # The temporary standalone kit has no adjacent practice client by default.
    check(methods in ([0, 0x84], [0, 0x84, 0x88], [0, 0x83], [0, 0x83, 0x85]), ("soul jumps", methods))
    check(len(direct) == 1 and (direct[0] == 19) == (len(methods) == 3), ("soul hit", methods, direct))
    return {"soul_methods": methods, "direct_hit": direct[0], "bleed": 8110}


def replay_lightning_training(client, path, rules):
    initial = path.read_bytes()
    stations = {}
    xyz, spawn = enter(client, initial, rules, training=True, training_stations=stations)
    attrs = read_player_attributes(initial)
    check(attrs[1] == 100 and attrs[42] == 6, "wrong lightning role")
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, 4002, target, *xyz, nav, 4002),
                   0, route=wire.ROUTE_CURRENT_GZS)
    down = client.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHB", 0x70, 0x8E, target, 1)))[0]
    check(0 < struct.unpack_from("<i", down, 5)[0] <= 50, "lightning knockdown")
    client.receive(1, accept=lambda p: p == struct.pack("<BBHBii", 0x70, 0x8E, target, 0, 0, 0))
    group = {struct.unpack_from("<H", p, 2)[0] for name, p in stations.items() if name.startswith("群攻")}
    center = stations["群攻·中"]
    point = struct.unpack_from("<fffQ", center, 13)
    # Supply a separate ground destination and player position, without selecting an actor.
    def area(key):
        # A click can omit Y. The target still lies on the platform mesh.
        click = (point[0], 0., point[2], 0 if key == 4010 else point[3])
        client.request(struct.pack("<BBHH2xfffQfffQI", 0x4A, 2, key, 0, *click, *xyz, nav, key),
                       0, route=wire.ROUTE_CURRENT_GZS)
        start = client.receive(1, accept=lambda p: p[:2] == b"\x70\x88" and
                               struct.unpack_from("<H", p, 4)[0] == key)[0]
        check(struct.unpack_from("<H", start, 6)[0] == 0 and struct.unpack_from("<ffQ", start, 15) ==
              (point[0], point[2], point[3]), ("wrong ground aim", key, start.hex()))

    area(4010)
    # Queue Arc during the storm's cast. Its first pulse and Arc's start
    # may be delivered together. Count only victims at the remote station.
    time.sleep(.9)
    client.request(struct.pack("<BBHH2xfffQfffQI", 0x4A, 2, 4004, 0, *point, *xyz, nav, 4004),
                   0, route=wire.ROUTE_CURRENT_GZS)
    arc = struct.pack("<H", 4004)
    events = client.receive(26, accept=lambda p: (
        is_damage(p) and struct.unpack_from("<H", p, 2)[0] in group
        or p[:4] == struct.pack("<BBH", 0x70, 0xBB, 503)
        or p[:2] == b"\x70\x88" and p[4:6] == arc and p[8] == 0), timeout=16)
    check(all(p[1] != 0xBB for p in events), "unexpected extra storm effect")
    check([i for i, p in enumerate(events) if p[1] == 0x88] == [5], "arc must start after first wave")
    ids = [struct.unpack_from("<H", p, 2)[0] for p in events if is_damage(p)]
    check(all(len(set(ids[i:i+5])) == 5 and set(ids[i:i+5]) <= group for i in range(0, 25, 5)),
          ("lightning field targets", ids))
    area(4012)
    stuns = client.receive(5, accept=lambda p: p[:2] == b"\x70\x8f" and
                           p[4:7] == struct.pack("<BH", 0, 18271), timeout=6)
    victims = {struct.unpack_from("<H", p, 2)[0] for p in stuns}
    check(len(victims) == 5 and victims <= group, ("thunder targets", victims))
    line = {struct.unpack_from("<H", p, 2)[0] for name, p in stations.items() if name.startswith("直线")}
    last = struct.unpack_from("<H", stations["直线·七"], 2)[0]
    time.sleep(1.2)
    for key in (4006, 4035):
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, key, last, *xyz, nav, key),
                       0, route=wire.ROUTE_CURRENT_GZS)
        client.receive(1, accept=lambda p: p[:2] == b"\x70\x88" and struct.unpack_from("<H", p, 4)[0] == key)
        expected = line if key == 4006 else {last}
        hits = client.receive(len(expected), accept=lambda p: is_damage(p) and
                              struct.unpack_from("<H", p, 2)[0] in line and struct.unpack_from("<I", p, 4)[0] > 0)
        check({struct.unpack_from("<H", p, 2)[0] for p in hits} == expected, ("line targets", key))
        time.sleep(.5)
    return {"field_hits": len(ids), "stuns": len(victims), "aim": point[:3], "line_targets": len(line)}


def replay_handoff(client, path, rules, career):
    """Replay held Qimen input or two Arcs separated by a move on the practice line."""
    stations = {}
    xyz, dummy = enter(client, path.read_bytes(), rules, training=True, training_stations=stations)
    moving = career == 6
    victim = stations["直线·一"] if moving else dummy
    target, = struct.unpack_from("<H", victim, 2)
    nav, = struct.unpack_from("<Q", victim, 25)
    first, follow = (4004, 4004) if moving else (3002, 3021)
    starts, damage = [], []
    interruptions = []

    def cast(key, stamp):
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, key, 0 if moving else target, *xyz, nav, stamp),
                       0, route=wire.ROUTE_CURRENT_GZS)

    def observe(packet):
        if packet[:2] == b"\x70\x88" and not packet[8]:
            key, = struct.unpack_from("<H", packet, 4)
            if key in (first, follow):
                starts.append((key, *struct.unpack_from("<ff", packet, 15)))
        if packet[:2] == b"\x70\x87" or (len(starts) < 2 and packet[:3] == b"\x70\xba\x00"):
            interruptions.append(packet.hex())
        if is_damage(packet, target):
            damage.append(struct.unpack_from("<I", packet, 4)[0])
            return True
        return False

    cast(first, 1)
    if moving:
        client.receive(1, accept=observe, timeout=6)
        cast(follow, 2)
        time.sleep(.04)
        destination = struct.unpack_from("<fffQ", stations["直线·二"], 13)
        client.request(wire.encode_world_move(*destination), 0, route=wire.ROUTE_CURRENT_GZS)
    else:
        client.receive(1, accept=lambda packet: observe(packet) or bool(starts), timeout=6)
        begin = time.monotonic()
        for stamp, offset in enumerate((.47, .65, .76, .92, 1.04), 2):
            time.sleep(max(0., begin + offset - time.monotonic()))
            cast(follow, stamp)
        client.receive(1, accept=observe, timeout=6)
        if len(starts) == 1:
            cast(follow, 7)
    client.receive(1, accept=observe, timeout=6)
    check([key for key, _, _ in starts] == [first, follow] and len(damage) == 2 and all(damage)
          and not interruptions, ("skill handoff", starts, damage, interruptions))
    if moving:
        check(starts[1][1] > starts[0][1], ("second Arc used stale position", starts))
    return {"starts": starts, "damage": damage}


def replay_soldier_bar(client, xyz, spawn):
    """Enter with a fresh Qimen role and a visible hostile practice dummy."""
    target, = struct.unpack_from("<H", spawn, 2)
    dest = struct.unpack_from("<fffQ", spawn, 13)

    def send(body):
        client.request(body, 0, route=wire.ROUTE_CURRENT_GZS)

    def expect(prefix, timeout=6):
        return client.receive(1, accept=lambda p: p.startswith(prefix), timeout=timeout)[0]

    def command(op, first, second):
        send(struct.pack("<BBHH3x", 0x29, op, first, second))

    send(struct.pack("<BBHH22xfffQI", 0x4a, 2, 3093, 0, *xyz, 0, 3093))
    start = client.receive(1, accept=lambda p: p[1] == 0x88 and struct.unpack_from("<H", p, 4)[0] == 3093)[0]
    owner, = struct.unpack_from("<H", start, 2)
    create = client.receive(1, accept=lambda p: p[1] == 0xb4 and struct.unpack_from("<H", p, 4)[0] == 2460)[0]
    actor, = struct.unpack_from("<H", create, 2)
    expect(struct.pack("<BBBiii", 0x70, 0xf1, 45, 2030, 0, 0))
    expect(struct.pack("<BBHBHHHII", 0x70, 0x85, owner, 20, 21, actor, 0, 0, 0))
    time.sleep(.85)
    send(wire.encode_world_move(*dest))
    expect(struct.pack("<BBHB", 0x70, 0x84, actor, 1))
    expect(struct.pack("<BBHB", 0x70, 0x81, actor, 1))
    expect(struct.pack("<BBHB", 0x70, 0x81, actor, 8))
    time.sleep(.5)
    command(0x8d, 0, 7265)
    expect(struct.pack("<BBBHH", 0x70, 0xba, 0xb4, 0, 7265))
    command(0x8e, 0, target)
    expect(struct.pack("<BBBHH", 0x70, 0xba, 0xb6, 1, 0))
    expect(struct.pack("<BBHHH", 0x70, 0x88, actor, 7265, target))
    expect(struct.pack("<BBBH", 0x70, 0xba, 0xb5, 7265))
    hits = client.receive(3, accept=lambda p: is_damage(p, target), timeout=6)
    pulses = [struct.unpack_from("<I", hit, 4)[0] for hit in hits]
    check(all(pulses), ("soldier damage", pulses))
    command(0x8e, 1, 0)
    expect(struct.pack("<BBBHH", 0x70, 0xba, 0xb6, 0, 0))
    send(struct.pack("<BBHH22x", 0x4a, 10, 7273, target))
    expect(struct.pack("<BBHHH", 0x70, 0x88, actor, 7273, target))
    expect(struct.pack("<BBHBH", 0x70, 0x8f, target, 0, 3832))
    time.sleep(1.4)
    command(0x8e, 1, 0)
    expect(struct.pack("<BBBHH", 0x70, 0xba, 0xb6, 0, 0))
    buffs = []
    for key, group in ((3063, 13134), (3064, 13133), (3065, 13135)):
        send(struct.pack("<BBHH22xfffQI", 0x4a, 2, key, 0, *dest, key))
        expect(struct.pack("<BBHBH", 0x70, 0x8f, actor, 0, group))
        buffs.append(group)
        time.sleep(.65)
    for method in (0, 1):
        send(bytes((0x47, method)))
        expect(struct.pack("<BBHB", 0x70, 0x84, owner, method))
    return {"soldier": actor, "pulses": pulses, "debuff": 3832, "buffs": buffs}


def replay_qimen_training(client, path, rules):
    initial = path.read_bytes()
    xyz, spawn = enter(client, initial, rules, training=True)
    attrs = read_player_attributes(initial)
    check(attrs[1] == 100 and attrs[42] == 4, "wrong qimen training role")
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    seen = []

    def cast(key):
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, key, target, *xyz, nav, key),
                       0, route=wire.ROUTE_CURRENT_GZS)
        hit = client.receive(1, accept=lambda p: seen.append(p) or is_damage(p, target), timeout=8)[0]
        return struct.unpack_from("<I", hit, 4)[0]

    # Live Qimen click fell through to height 0 (rectangle 0xa1400000000000ac).
    # An omitted Y must resolve to face 21 of the 02020 platform in the start packet.
    client.request(struct.pack("<BBHH2xfffQfffQI", 0x4A, 2, 3061, 0, 661.883, 0., 471.796, 0,
                               *xyz, nav, 3061), 0, route=wire.ROUTE_CURRENT_GZS)
    ring, = client.receive(1, accept=lambda p: p[:2] == b"\x70\x88" and
                           struct.unpack_from("<H", p, 4)[0] == 3061)
    check(ring[15:] == struct.pack("<ffQ", 661.883, 471.796, 0x2220000000000015),
          ("Qimen platform", ring.hex()))
    time.sleep(2)
    first = cast(3002)
    time.sleep(.5)
    second = cast(3004)
    client.receive(1, accept=lambda p: seen.append(p) or p == struct.pack(
        "<BBHBii", 0x70, 0x8E, target, 0, 0, 0), timeout=6)
    client.receive(1, accept=lambda p: seen.append(p) or (p[:2] == b"\x70\x8f" and p[4] == 1
                   and struct.unpack_from("<H", p, 5)[0] == 13141), timeout=7)
    status = [struct.unpack_from("<Bii", p, 4) for p in seen if p[:4] == struct.pack("<BBH", 0x70, 0x8E, target)]
    marks = [struct.unpack_from("<BH", p, 4) for p in seen if p[:2] == b"\x70\x8f"
             and 13141 <= struct.unpack_from("<H", p, 5)[0] <= 13145]
    check(first and second and [s[0] for s in status] == [5, 1, 2, 0] and status[0] == (5, 5, 25)
          and 0 < status[1][1] <= 25 and 0 < status[2][1] <= 30, ("launch and landing", status))
    check(marks == [(0, 13141), (1, 13141), (0, 13142), (1, 13142), (0, 13141), (1, 13141)],
          ("qimen seal stacking and decay", marks))
    # Cross the seam from platform face 22 to 23 during a run. The local
    # player must receive a mode-8 correction at the cast point before 0x88.
    area = 0x2220000000000017
    client.request(wire.encode_world_move(662., xyz[1], 466., area), 0, route=wire.ROUTE_CURRENT_GZS)
    client.receive(1, accept=lambda p: p[1] == 0x81 and p[4] == 0x81)
    time.sleep(.68)
    client.request(struct.pack("<BBHH22xfffQI", 0x4a, 2, 3002, target, 662., 348.6874,
                               466.995, area, 3002), 0, route=wire.ROUTE_CURRENT_GZS)
    stop, = client.receive(1, accept=lambda p: p[1] == 0x81 and p[4] in (7, 8))
    point = struct.unpack_from("<fffQ", stop, 5)
    check(stop[4] == 8 and point[3] == area and point[0] == 662 and abs(point[2] - 466.995) < .001,
          ("running cast returned to stale position", point))
    client.receive(1, accept=lambda p: p[1] == 0x88 and struct.unpack_from("<H", p, 4)[0] == 3002)
    client.receive(1, accept=lambda p: is_damage(p, target))
    return {"damage": [first, second], "posture": status, "marks": marks, "stop": point}


def replay_training(client, path, rules):
    initial = path.read_bytes()
    xyz, spawn = enter(client, initial, rules, training=True)
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    attrs = read_player_attributes(initial)
    check(attrs[1] == 100 and attrs[42] == 3, "wrong training role")
    frames = []

    def wait(predicate):
        try:
            return client.receive(1, accept=lambda p: frames.append(p) or predicate(p), timeout=9)[0]
        except TimeoutError as exc:
            raise AssertionError([p[:12].hex() for p in frames[-22:]]) from exc

    def cast(key):
        client.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, key, target, *xyz, nav, key),
                       0, route=wire.ROUTE_CURRENT_GZS)
        return wait(lambda p: p[:2] == b"\x70\x88" and struct.unpack_from("<H", p, 4)[0] == key)

    actor, = struct.unpack_from("<H", cast(15), 2)
    wait(lambda p: p == struct.pack("<BBHBii", 0x70, 0x8E, actor, 6, 0, 0))
    # Continue processing acknowledgements across the training idle timer.
    try:
        early = client.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHB", 0x70, 0x8E, actor, 0)),
                               timeout=6)
    except TimeoutError:
        early = []
    check(not early, "guard cancelled without input")
    cast(15)
    wait(lambda p: p == struct.pack("<BBHBii", 0x70, 0x8E, actor, 0, 0, 0))
    time.sleep(.45)
    cast(3006)
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 0, 64)))
    time.sleep(.45)
    damage = {}
    for key in (3007, 3008, 3059):
        cast(key)
        hit = wait(lambda p: is_damage(p, target))
        damage[key] = struct.unpack_from("<I", hit, 4)[0]
        wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x85, target, 8, 100)))
        time.sleep(.25)
    cast(3049)
    hit = wait(lambda p: is_damage(p, target))
    damage[3049] = struct.unpack_from("<I", hit, 4)[0]
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 0, 12145)))
    rising = wait(lambda p: p.startswith(struct.pack("<BBHB", 0x70, 0x8E, target, 2)))
    # Wall-clock polling can enter a frame late. The deterministic replay
    # checks all 30 frames, late recipients get the remaining frame count.
    check(0 < struct.unpack_from("<i", rising, 5)[0] <= 30, ("stand-up duration", rising.hex()))
    wait(lambda p: p == struct.pack("<BBHBii", 0x70, 0x8E, target, 0, 0, 0))
    cast(3051)
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 0, 12004)))
    time.sleep(.35)
    cast(3016)
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 0, 75)))
    time.sleep(1.55)
    cast(3020)
    for pulse in range(10):
        wait(lambda p: is_damage(p, target))
        if pulse == 0:
            array_start = len(frames)
    fight = struct.pack("<BBHB", 0x70, 0x85, actor, 1)
    transitions = [p[5] for p in frames if p.startswith(fight)]
    check(transitions in ([1], [1, 0, 1]) and not any(p.startswith(fight) and not p[5]
          for p in frames[array_start:]), ("training combat toggled between hits", transitions))
    slots = {}
    for packet in frames:
        if packet[:4] == struct.pack("<BBH", 0x70, 0x8F, actor):
            remove, group, slot = struct.unpack_from("<BHH", packet, 4)
            if remove:
                check(slots.pop(slot, None) == group, ("wrong state removed", slot, group))
            else:
                check(1 <= slot <= 100 and slot not in slots, ("shared buff slot", slot, group))
                slots[slot] = group
    check(75 in slots.values(), ("lost resonance", slots))
    cast(42)
    move = wait(lambda p: p.startswith(struct.pack("<BBHB", 0x70, 0x81, actor, 8)))
    wait(lambda p: p.startswith(struct.pack("<BBH", 0x70, 0xB6, 10)) and
         struct.unpack_from("<I", p, 4)[0] > attrs[10] - attrs[10] // 5)
    check(all(damage.values()) and not any(p.startswith(struct.pack("<BBH", 0x70, 0x80, target))
                                           for p in frames), "dummy died or took no damage")
    check(any(p.startswith(struct.pack("<BBHI", 0x70, 0xB6, 10, attrs[10] - attrs[10] // 5))
              for p in frames), "missing dodge stamina cost")
    if not any(p.startswith(fight) and not p[5] for p in frames[array_start:]):
        wait(lambda p: p.startswith(fight) and not p[5])
    cast(3122)
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 0, 12146)))
    for strike in range(5):
        wait(lambda p: is_damage(p, target))
    wait(lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, actor, 1, 12146)))
    return dict(level=attrs[1], dummy=target, damage=damage, array_hits=pulse + 1,
                dash_hits=strike + 1, resonance_slot=next(i for i, group in slots.items() if group == 75),
                dodge=struct.unpack_from("<fff", move, 5))


def replay(client, path, rules):
    initial = path.read_bytes()
    xyz, spawn = enter(client, initial, rules)
    target, = struct.unpack_from("<H", spawn, 2)
    nav, = struct.unpack_from("<Q", spawn, 25)
    frames = []

    def wait(predicate, timeout=8):
        def record(body):
            frames.append(body)
            return predicate(body)
        try:
            return client.receive(1, accept=record, timeout=timeout)[0]
        except TimeoutError as exc:
            raise AssertionError([p[:10].hex() for p in frames[-18:]]) from exc

    def send(body):
        client.request(body, 0, route=wire.ROUTE_CURRENT_GZS)

    zero = struct.pack("<BBHBH", 0x70, 0x85, target, 8, 0)
    career = read_player_attributes(initial)[42]
    if career == 3:
        send(struct.pack("<BBHH22xfffQI", 0x4A, 2, 3001, target, *xyz, nav, 17))
        wait(lambda b: b.startswith(zero), 40)
        casts = 1
        mana = 0
    else:
        check(career == 6, "unsupported gateway replay profile")
        for casts in range(1, 7):
            send(struct.pack("<BBHH22xfffQI", 0x4A, 2, 4001, target, *xyz, nav, 17))
            wait(lambda b: is_damage(b, target))
            if any(p.startswith(zero) for p in frames):
                break
            time.sleep(.15)
        mana = 13 * casts
    corpse = struct.pack("<BBHB", 0x70, 0x80, target, 1)
    wait(lambda b: b == corpse)
    send(struct.pack("<BBH24x", 0x4A, 7, target))
    removed = struct.pack("<BBHB", 0x70, 0x80, target, 2)
    dialog = struct.pack("<BBBH", 0x70, 0xBA, 7, target)
    if wait(lambda b: b == removed or b.startswith(dialog)) != removed:
        send(bytes.fromhex("290e00000000000000"))
        wait(lambda b: b == removed, 10)
    replacement = wait(is_sentry, 22)
    successor, = struct.unpack_from("<H", replacement, 2)
    wait(lambda b: b[:5] == struct.pack("<BBHB", 0x70, 0x85, successor, 0x22))
    check(successor != target and replacement[10] & 127 == 100, "sentry did not respawn at full health")
    before, final = read_player_attributes(initial), path.read_bytes()
    after = read_player_attributes(final)
    attacks = [struct.unpack_from("<H", p, 4)[0] for p in frames
               if p[:4] == struct.pack("<BBH", 0x70, 0x88, target)]
    loss = sum(struct.unpack_from("<I", p, 4)[0] for p in frames if p[:2] == b"\x70\x91" and p[-1] == 3)
    check(attacks and set(attacks) <= {6010, 6011}, f"counterattack sequence {attacks}")
    spent = {7: 0, 8: 0}
    recovered = {7: 0, 8: 0}
    current = {k: before[k] for k in spent}
    for p in frames:
        if p[:2] != b"\x70\xb6":
            continue
        key, value = struct.unpack_from("<Hi", p, 2)
        if key in current:
            delta = value - current[key]
            if delta > 0:
                check(delta <= (12 if key == 7 else 13), ("unexpected recovery", key, delta))
                recovered[key] += delta
            else:
                spent[key] -= delta
            current[key] = value
    check(loss > 0 and spent == {7: loss, 8: mana} and all(after[k] == current[k] for k in current),
          ("resource changes", spent, recovered, loss, mana, current, after))
    check(recovered[7] > 0 and (not mana or recovered[8] > 0), ("no recovery after combat", recovered))
    drops = [p for p in frames if p[:4] == struct.pack("<BBH", 0x70, 0x8D, target)]
    rewards = {}
    for p in drops:
        item, = struct.unpack_from("<H", p, 8)
        if item:
            rewards[item] = rewards.get(item, 0) + int.from_bytes(p[5:8], "little")
            check(p[:5] + bytes(5) in drops, "drop slot was not cleared")
    check(after.get(35, 0) - before.get(35, 0) == rewards.get(MONEY, 0), "currency mismatch")
    for item, count in rewards.items():
        if item != MONEY:
            def quantity(blob):
                return sum(i["quantity"] for i in read_player_items(blob).values()
                           if i["box"] == 1 and i["template_id"] == item)
            check(item != 880 and quantity(final) - quantity(initial) == count, "field loot mismatch")
    return dict(career=career, target=target, requests=casts, counterattacks=attacks, hp_loss=loss,
                rewards=rewards, respawn=successor, recovered=recovered)


def replay_switch(client, gateway, status, root, rules):
    import socket
    from gateway_line import read_test_ticket
    from verify_original_client_entry import OriginalClientReplay, wait_for_status

    models = (923, 922, 920, 921, 924, 925, 926, 927, 919, 931)
    artifacts = (101, 2, 201, 301, 401, 501, 703, 601, 2301, 2201)
    weapons = (828, 828, 201, 201, 401, 401, 601, 601, 401, 201)
    path = status.parent / "saves" / "90001.v11.bin"
    def test(peer, career):
        save = (root / "roles" / str(career) / "saves" / path.name).read_bytes()
        check(path.read_bytes() == save, ("wrong template", career))
        i = career - 1
        equipment = (models[i], 65535, 0, 0, 0, weapons[i], artifacts[i], models[i])
        stations = {}
        xyz, spawn = enter(peer, save, rules, training=True, training_stations=stations, equipment=equipment)
        target, = struct.unpack_from("<H", spawn, 2)
        nav, = struct.unpack_from("<Q", spawn, 25)
        def cast(key, recipient=target, *, observe=None):
            peer.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, key, recipient, *xyz, nav, key),
                         0, route=wire.ROUTE_CURRENT_GZS)
            def started(p):
                if observe:
                    observe(p)
                return (p[:2] == b"\x70\x88" and struct.unpack_from("<H", p, 4)[0] == key) or p[:3] == b"\x70\xba\x00"

            feedback, = peer.receive(1, accept=started, timeout=7)
            check(feedback[1] == 0x88, ("cast rejected", career, key, feedback[:9].hex()))
            return struct.unpack_from("<H", feedback, 2)[0]

        def hit(recipient=target):
            peer.receive(1, accept=lambda p: is_damage(p, recipient), timeout=8)

        buffs = {1: (2038, 11003), 5: (4036, 507), 6: (4019, 122), 9: (4068, 7536), 10: (3110, 13513)}
        if career in buffs:
            key, group = buffs[career]
            cast(key, 0)
            peer.receive(1, accept=lambda p: p[:2] == b"\x70\x8f" and p[4:7] == struct.pack("<BH", 0, group))
            time.sleep(1.35)
        if career == 10:
            cast(3121)
            hit()
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 13553)))
            time.sleep(1.15)
            cast(3107)
            hit()
            time.sleep(1.2)
        if career in (1, 4, 5, 6, 7, 8, 9):
            if career == 1:
                cast(2035, 0)
                time.sleep(2)
                cast(2059)
                hit()
                time.sleep(.7)
                # Fury alone decays outside combat. Keep attacking to pay for 2045.
                cast(2001)
                peer.receive(1, accept=lambda p: p[:4] == struct.pack("<BBH", 0x70, 0xB6, 9) and
                             struct.unpack_from("<I", p, 4)[0] >= 30, timeout=24)
            series = {1: 2045, 4: 3069, 5: 4044, 6: 4045, 7: 5053, 8: 5054, 9: 4079}
            # Separate periodic damage from later single-hit assertions.
            boss = struct.unpack_from("<H", stations["群攻·中"], 2)[0] if career in (7, 8) else target
            cast(series[career], boss)
            for _ in range(2 if career == 1 else 3):
                hit(boss)
            time.sleep(1.35)
        if career == 2:
            cast(2030)
            # Account for every rage packet in wire order. A buffered 2003 can
            # start after another basic hit has already credited rage.
            rage = []
            stun = struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 18271)
            seen = set()

            def charge_ready(p):
                if p.startswith(struct.pack("<BBH", 0x70, 0xB6, 9)):
                    rage.append(struct.unpack_from("<i", p, 4)[0])
                if is_damage(p, target):
                    seen.add("damage")
                if p.startswith(stun):
                    seen.add("stun")
                if len(seen) == 2 and rage and rage[-1] >= 10 and "ready" not in seen:
                    seen.add("ready")
                    return True
                return False

            peer.receive(1, accept=charge_ready, timeout=12)
            check(rage[0] == 10, ("charge gain", rage))
            time.sleep(1)
            cast(2003, observe=charge_ready)
            payment, = peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBH", 0x70, 0xB6, 9)))
            check(struct.unpack_from("<i", payment, 4)[0] == rage[-1] - 10, ("rage cost", rage, payment.hex()))
            hit()
            time.sleep(.3)
        elif career == 4:
            cast(3022, 0)
            orb, = peer.receive(1, accept=lambda p: p[:2] == b"\x70\xb4" and struct.unpack_from("<H", p, 4)[0] == 3215)
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHH", 0x70, 0x88,
                                                                      struct.unpack_from("<H", orb, 2)[0], 3056)))
            time.sleep(1.1)
            cast(3034, 0)
            peer.receive(1, accept=lambda p: p[1] == 0x8F and p[4:7] == struct.pack("<BH", 0, 2029))
            time.sleep(.85)
            cast(3033, 0)
            peer.receive(1, accept=lambda p: p[1] == 0x88 and p[8] == 0x82)
            peer.receive(1, accept=lambda p: p[1] == 0x8F and p[4:7] == struct.pack("<BH", 0, 128))
            time.sleep(.85)
            cast(3054, 0)
            peer.receive(1, accept=lambda p: p[1] == 0x8F and p[4:7] == struct.pack("<BH", 0, 13001))
            time.sleep(1.3)
            for key, template, level in ((3086, 2439, 81), (3093, 2460, 95), (3092, 2476, 92)):
                owner = cast(key, 0)
                packet, = peer.receive(1, accept=lambda p: p[:2] == b"\x70\xb4" and
                                       struct.unpack_from("<H", p, 4)[0] == template, timeout=6)
                check(packet[9] == level, ("wrong summon level", key))
                summon = struct.unpack_from("<H", packet, 2)[0]
                peer.receive(1, accept=lambda p: p == struct.pack("<BBHBHHHII", 0x70, 0x85, summon, 20, 0, owner, 0, 0, 0))
                kind, fight = {3086: (20, 2009), 3093: (21, 2030), 3092: (22, 2046)}[key]
                peer.receive(1, accept=lambda p: p == struct.pack("<BBBiii", 0x70, 0xF1, 0x2D, fight, 0, 0))
                peer.receive(1, accept=lambda p: p == struct.pack("<BBHBHHHII", 0x70, 0x85, owner, 20, kind, summon, 0, 0, 0))
                time.sleep(.8)
            king = struct.unpack_from("<H", packet, 2)[0]
            for key, group in ((3063, 13134), (3064, 13133), (3065, 13135)):
                cast(key, 0)
                peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, king, 0, group)))
                time.sleep(.7)
            cast(3123)
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHH", 0x70, 0x88, king, 3125)))
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHB", 0x70, 0x81, king, 6)))
            hit()
            cast(3076, 0)
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHH", 0x70, 0x88, king, 3077)))
            peer.receive(1, accept=lambda p: p[:4] == struct.pack("<BBH", 0x70, 0xBB, 602))
            peer.receive(1, accept=lambda p: p == struct.pack("<BBHB", 0x70, 0x80, king, 1))
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 18272)))
            # Allow the normal out-of-combat MP pulses to fund both summon and command.
            if read_player_attributes(path.read_bytes())[8] < 265:
                peer.receive(1, accept=lambda p: p[:4] == struct.pack("<BBH", 0x70, 0xB6, 8) and
                             struct.unpack_from("<I", p, 4)[0] >= 265, timeout=45)
            time.sleep(.4)
            cast(3086, 0)
            peer.receive(1, accept=lambda p: p[:2] == b"\x70\xb4" and struct.unpack_from("<H", p, 4)[0] == 2439)
            time.sleep(.8)
            cast(3005)
            hit()
            cast(3052, 0)
            time.sleep(1.3)
        elif career != 1:
            key = {3: 3007, 5: 4094, 6: 4002, 7: 5074, 8: 5076, 9: 4098, 10: 3120}[career]
            cast(key)
            hit()
            time.sleep(1)
        if career == 7:
            for key, template, action, state in ((5050, 67, 5051, 9120), (5072, 34066, 5073, 1111)):
                owner = cast(key, 0)
                packet, = peer.receive(1, accept=lambda p: p[:2] == b"\x70\xb4" and
                                       struct.unpack_from("<H", p, 4)[0] == template, timeout=6)
                flag = struct.unpack_from("<H", packet, 2)[0]
                peer.receive(1, accept=lambda p: p == struct.pack("<BBHBHHHII", 0x70, 0x85, flag, 20, 0, owner, 0, 0, 0))
                peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHH", 0x70, 0x88, flag, action)))
                peer.receive(1, accept=lambda p: p[:2] == b"\x70\x8f" and
                             p[4:7] == struct.pack("<BH", 0, state), timeout=8)
        if career == 8:
            cast(5007, 0)
            peer.receive(1, accept=lambda p: p[:2] == b"\x70\x8f" and p[4:7] == struct.pack("<BH", 0, 8204))
            time.sleep(1.6)
            cast(5045)
            hit()
            peer.receive(1, accept=lambda p: p.startswith(struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 9145)))
            time.sleep(1.2)
            cast(5007, 0)
            peer.receive(1, accept=lambda p: p[:2] == b"\x70\x8f" and p[4:7] == struct.pack("<BH", 1, 8204))
            time.sleep(.45)
        if career in (7, 8):
            dummy, = struct.unpack_from("<H", stations["驱散陪练"], 2)
            cast(5047 if career == 7 else 5004, dummy)
            expected = {18168}  # Category 19 survives both single and mass dispels.
            removed = peer.receive(len(expected), accept=lambda p: p.startswith(
                struct.pack("<BBHB", 0x70, 0x8F, dummy, 1)), timeout=6)
            check({struct.unpack_from("<H", p, 5)[0] for p in removed} == expected, "dispel icons")
            time.sleep(1.2)
            cast(5048 if career == 7 else 5067)
            peer.receive(1, accept=lambda p: p.startswith(
                struct.pack("<BBHBH", 0x70, 0x8F, target, 0, 9109 if career == 7 else 8254)), timeout=6)
            hit()
        basic = read_player_shortcut_properties(save)[23][0]
        peer.request(struct.pack("<BBHH22xfffQI", 0x4A, 2, basic, target, *xyz, nav, basic),
                     0, route=wire.ROUTE_CURRENT_GZS)
        peer.receive(1, accept=lambda p: p[:2] == b"\x70\x88" and struct.unpack_from("<H", p, 4)[0] == basic,
                     timeout=9)
        peer.receive(1, accept=lambda p: is_damage(p, target), timeout=9)

    first = wait_for_status(status, gateway, lambda d: bool(d["training"]), 8)["training"]["career"]
    test(client, first)
    for career in [i for i in range(1, 11) if i != first] + [first]:
        token = publish_career_request(status, career)
        result = wait_for_status(status, gateway, lambda d: d["training"]["request"] == token, 8)
        check(result["training"]["career"] == career and not result["training"]["error"]
              and not result["gateway_snapshot"]["world"]["members"], result["training"])
        ticket = read_test_ticket(("127.0.0.1", result["line_entry"]["port"]))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
            peer.settimeout(6)
            peer.connect(ticket["address"])
            test(OriginalClientReplay(peer, ticket), career)
    check(not result["gateway_snapshot"]["stats"]["rust_position_rejections"], "stale Rust position")
    return {"switches": 10, "equipment_and_basic_attacks": 11, "active_careers": 10, "summons": 4, "soldier_orders": 2,
            "series": 7, "self_buffs": 5, "ring_attacks": 2, "banners": 2, "soul_toggle": True}


def verify(archive, worker, career, *, revival=False, leave_dead=False, scene_id=80, training=False, switch=False,
           soldier_bar=False, handoff=False):
    with tempfile.TemporaryDirectory(prefix="field-gateway-") as work:
        root = Path(work) / "practice"
        _, rules = build_kit(archive, worker, root, scene_id=scene_id, training=training)
        launch, status = prepare_run(root, career, 0, 240)
        source = root / "roles" / str(career) / "saves" / "90001.v11.bin"
        baseline = source.read_bytes()
        with running_gateway(launch, root, status, startup_timeout=300) as (client, gateway):
            path = status.parent / "saves" / source.name
            if switch:
                result = replay_switch(client, gateway, status, root, rules)
            elif handoff:
                result = replay_handoff(client, path, rules, career)
            elif soldier_bar:
                result = replay_soldier_bar(client, *enter(client, path.read_bytes(), rules, training=True))
                from player_save_codec import read_soldier_auto
                check(read_soldier_auto(path.read_bytes(), 21) == [7265, 0], "saved automatic skills")
            elif training:
                training_replay = {1: replay_luosha_training, 3: replay_training,
                                   4: replay_qimen_training, 5: replay_fire_training,
                                   6: replay_lightning_training, 8: replay_soul_training}[career]
                result = training_replay(client, path, rules)
            elif revival or leave_dead:
                result = replay_revival(client, path, rules, leave=leave_dead)
            else:
                result = replay(client, path, rules)
        check(source.read_bytes() == baseline, "practice seed changed")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("worker", type=Path)
    parser.add_argument("--career", type=int, choices=range(1, 11), default=6)
    parser.add_argument("--scene-id", type=int, choices=(80, 133), default=80)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--training", action="store_true")
    modes.add_argument("--switch", action="store_true")
    modes.add_argument("--handoff", action="store_true", help="repeat Qimen or lightning input on scene 133")
    modes.add_argument("--soldier-bar", action="store_true", help="exercise the Qimen bar on scene 133")
    modes.add_argument("--revival", action="store_true", help="take a fatal counterattack and return to the portal")
    modes.add_argument("--leave-dead", action="store_true", help="return to selection after a fatal counterattack")
    args = parser.parse_args()
    if args.career in (2, 7, 9, 10) and not args.switch:
        parser.error("starting with this career requires --switch --scene-id 133")
    if args.soldier_bar:
        args.career, args.scene_id = 4, 133
    if args.handoff:
        if args.career not in (4, 6):
            parser.error("--handoff requires --career 4 or 6")
        args.scene_id = 133
    args.training |= args.switch or args.soldier_bar or args.handoff
    if args.training and args.scene_id != 133:
        parser.error("training replay requires --scene-id 133")
    if args.career in (1, 5, 8) and not args.training:
        parser.error("luosha, fire and soul replays require --training")
    if args.career == 4 and not args.training:
        parser.error("qimen uses --training --scene-id 133")
    if (args.revival or args.leave_dead) and args.career != 6:
        parser.error("revival uses the lightning profile")
    print(json.dumps(verify(args.archive, args.worker, args.career, scene_id=args.scene_id,
                            revival=args.revival, leave_dead=args.leave_dead, training=args.training,
                            switch=args.switch, soldier_bar=args.soldier_bar, handoff=args.handoff)))
