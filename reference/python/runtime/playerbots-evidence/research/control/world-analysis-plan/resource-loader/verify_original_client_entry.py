"""Replay the original client's lobby and scene entry over an isolated gateway."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time

from gateway_line import read_test_ticket
from configured_world import open_configured_world
import native_transport as wire
from player_save_codec import (
    decode_player_save, read_player_attributes, read_player_byte_flags, read_player_dword_flags, read_player_items,
    read_player_bit_flags, read_player_quest_status, read_player_quest_units, read_player_skills, relocate_player_save,
    read_player_shortcut_properties, update_player_attribute,
)
from verify_configured_scenes import make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check
from world_data import TableSet


class OriginalClientReplay:
    def __init__(self, peer, ticket):
        self.peer = peer
        private, public = wire.generate_dh_keypair()
        hello = wire.encode_hello(public, ticket["client_id"], ticket["token"])
        self.peer.send(wire.seal_frame(b"\x81" + hello[2:]))
        challenge = wire.decode_challenge(self.peer.recv(4096))
        self.slot = challenge["server_slot"]
        key = wire.derive_shared_key(private, challenge["server_pub128"])
        self.tx = wire.NativeQuickCrypt(key)
        self.rx = wire.NativeQuickCrypt(key)
        self.sender = wire.SafeSender(self.slot, channel=0)
        self.receiver = wire.SafeReceiver(0)
        self.active_cooldowns = set()

    def request(self, body, count=1, *, route=wire.ROUTE_GMS):
        message = wire.wrap_client_route(route, body)
        for packet in self.sender.queue(message, self.tx.transform):
            self.peer.send(packet)
        return self.receive(count)

    def _receive_frame(self):
        packet = self.peer.recv(4096)
        kind, _, _ = wire.open_frame(packet)
        if kind == wire.FRAME_ACK5:
            _, records = wire.decode_ack5(packet)
            if 0 in records:
                self.sender.apply_ack(records[0])
        elif kind == wire.FRAME_DATA:
            messages = self.receiver.feed(packet, lambda data: self.rx.transform(data, decrypt=True))
            self.peer.send(wire.encode_ack5(self.slot, {0: self.receiver.build_ack()}))
            for message in messages:
                if len(message) == 13 and message[:2] == b"\x70\xbf":
                    group, = struct.unpack_from("<H", message, 3)
                    if message[2] == 1:
                        self.active_cooldowns.add(group)
                    elif message[2] == 0:
                        self.active_cooldowns.discard(group)
            return messages
        elif kind == wire.FRAME_CLOSE:
            raise ValueError("gateway closed the replay while receiving world packets")
        return ()

    def receive(self, count, *, accept=None, timeout=6):
        replies = []
        original_timeout = self.peer.gettimeout()
        deadline = time.monotonic() + timeout
        try:
            while len(replies) < count:
                remaining = deadline - time.monotonic()
                check(remaining > 0, f"received {len(replies)} of {count} expected replies")
                self.peer.settimeout(remaining)
                for message in self._receive_frame():
                    if accept is None or accept(message):
                        replies.append(message)
        finally:
            self.peer.settimeout(original_timeout)
        check(len(replies) == count, f"unexpected number of replies: {len(replies)}")
        return replies

    def check_no_tutorial_after_leave(self):
        deadline = time.monotonic() + 5.3
        previous_timeout = self.peer.gettimeout()
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                self.peer.settimeout(remaining)
                try:
                    messages = self._receive_frame()
                except socket.timeout:
                    break
                check(not any(message[:2] in (b"\x70\xba", b"\x70\xff")
                              or message.startswith(b"\x70\xb7\x14") for message in messages),
                      "tutorial packet escaped after returning to selection")
        finally:
            self.peer.settimeout(previous_timeout)


def wait_for_status(path, gateway, predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check(gateway.poll() is None, f"isolated gateway exited with code {gateway.returncode}")
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, PermissionError):
            # Windows may briefly deny reads while the gateway replaces live.json.
            time.sleep(0.1)
            continue
        if predicate(snapshot):
            return snapshot
        time.sleep(0.1)
    raise TimeoutError("isolated gateway status did not reach the expected state")


def replay_bag_moves(client, save_path, expected_items):
    by_position = {item["position_code"]: item_id for item_id, item in expected_items.items()}
    check(all(slot in by_position for slot in (200, 201)) and 800 not in by_position,
          "bag replay requires two occupied backpack cells and an empty first expansion cell")
    moves = ((200, 800), (201, 800))
    expected = {item_id: item.copy() for item_id, item in expected_items.items()}
    for source, destination in moves:
        request = struct.pack("<BBHHHB", 0x29, 0x0A, source, destination, 0, 0)
        reply, = client.request(request, route=wire.ROUTE_CURRENT_GZS)
        check(reply == struct.pack("<BBBHH", 0x70, 0xCC, 3, source, destination),
              "bag move reply did not contain the expected positions")
        for old_pos, new_pos in ((source, destination), (destination, source)):
            if old_pos in by_position:
                box, slot = divmod(new_pos, 200)
                expected[by_position[old_pos]].update(position_code=new_pos, box=box, slot=slot)
        check(read_player_items(save_path.read_bytes()) == expected, "bag move checkpoint differed")
        by_position = {item["position_code"]: item_id for item_id, item in expected.items()}
    return expected, [list(move) for move in moves]


def replay_avatar_toggle(client, save_path, object_id, *, enabled, model):
    request = struct.pack("<BBHHHB", 0x29, 0x2C, 1815, 298, 0, 0)
    flag, appearance = client.request(request, 2, route=wire.ROUTE_CURRENT_GZS)
    check(flag == struct.pack("<BBBHB", 0x70, 0xB7, 5, 298, enabled)
          and appearance == struct.pack("<BBHBH", 0x70, 0x89, object_id, 0, model),
          "the costume toggle did not deliver the expected flag and character appearance")
    flags = read_player_bit_flags(save_path.read_bytes())
    check((298 in flags) == enabled and {299, 300, 301} <= flags,
          "costume toggle did not preserve the adjacent flags in the save")


def replay_staff_move(client, save_path, object_id, expected_items, *, equipping):
    source, request_target, actual_target = (203, 9, 1810) if equipping else (1810, 203, 203)
    request = struct.pack("<BBHHHB", 0x29, 0x0A, source, request_target, 0, 0)
    move, appearance = client.request(request, 2, route=wire.ROUTE_CURRENT_GZS)
    check(move == struct.pack("<BBBHH", 0x70, 0xCC, 3, source, actual_target)
          and appearance == struct.pack("<BBHBH", 0x70, 0x89, object_id, 5 << 1, 401 if equipping else 65535),
          "staff move did not deliver the expected item move and weapon appearance")
    staff_id, = (item_id for item_id, item in expected_items.items()
                 if item["position_code"] == source and item["template_id"] == 8913)
    box, slot = divmod(actual_target, 200)
    expected_items = {**expected_items,
                      staff_id: {**expected_items[staff_id], "position_code": actual_target, "box": box, "slot": slot}}
    check(read_player_items(save_path.read_bytes()) == expected_items, "staff move altered other saved item data")
    return expected_items


def replay_gift_box(client, save_path, expected_items, *, actor=None):
    gift_id, = (item_id for item_id, item in expected_items.items()
                if item["template_id"] == 12075 and item["position_code"] == 202)
    request = struct.pack("<BBHHHB", 0x29, 0x0B, 202, 0, 0, 0)
    unlock = struct.pack("<BBBHB", 0x70, 0xCC, 11, 202, 255)
    checkpoint = save_path.read_bytes()
    start = time.monotonic()
    start_frames = client.request(request, 3 if actor is not None else 2, route=wire.ROUTE_CURRENT_GZS)
    check(start_frames[:2] == [bytes.fromhex("70cb0321003200"), unlock],
          "gift opening did not start the native progress timer")
    if actor is not None:
        pose = start_frames[2]
        check(len(pose) == 31 and pose[:9] == struct.pack("<BBHHHB", 0x70, 0x88, actor, 7, 0, 0),
              "gift opening did not start the character animation")
    check(client.request(request, route=wire.ROUTE_CURRENT_GZS) == [unlock]
          and save_path.read_bytes() == checkpoint, "repeated use altered the pending gift")
    result = client.receive(12 if actor is not None else 10)
    if actor is not None:
        check(result[10:] == [bytes.fromhex("70cb0321000100"),
                              struct.pack("<BBH5x", 0x70, 0x87, actor) + pose[9:15]],
              "gift opening did not stop the original character animation")
        result = result[:10]
    check(time.monotonic() - start >= 1.95, "gift was awarded before the configured duration")
    expected_grants = [(11829, 200, 1), (47837, 204, 2), (11855, 205, 1), (12217, 206, 1)]
    for add, notice, (template, position, count) in zip(result[0:8:2], result[1:8:2], expected_grants):
        check(add[:3] == b"\x70\xcc\x00" and len(add) == 127
              and struct.unpack_from("<5H", add, 4) == (template, position, 0, 0, count) and add[14] & 8
              and notice == struct.pack("<BBBHHB", 0x70, 0xCC, 4, template, count, 1),
              "gift output item or acquisition notice differs")
    check(result[-2:] == [bytes.fromhex("70cc01ca00"), bytes.fromhex("70cc052b2f010007")],
          "gift consumption messages differ")
    after = read_player_items(save_path.read_bytes())
    check(gift_id not in after and {key: after[key] for key in expected_items if key != gift_id}
          == {key: item for key, item in expected_items.items() if key != gift_id}, "gift altered other inventory")
    actual = {(item["template_id"], item["position_code"], item["quantity"])
              for key, item in after.items() if key not in expected_items and item["bound"]}
    check(actual == set(expected_grants), "gift checkpoint did not contain the configured grants")
    return after, expected_grants


@contextmanager
def running_gateway(launch, root, status, *, startup_timeout=150):
    status.unlink(missing_ok=True)
    gateway = subprocess.Popen(launch, cwd=root, stdout=subprocess.DEVNULL)
    try:
        ready = wait_for_status(status, gateway, lambda data: data["terrain_loaded"], startup_timeout)
        check(ready["line_entry"]["port"] % 4 == 0 and ready["port"] % 4 == 0,
              "incompatible original client line or world port")
        ticket = read_test_ticket(("127.0.0.1", ready["line_entry"]["port"]))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
            peer.settimeout(6)
            peer.connect(ticket["address"])
            yield OriginalClientReplay(peer, ticket), gateway
    finally:
        if gateway.poll() is None:
            gateway.terminate()
        gateway.wait(timeout=10)


def replay_entry(client, name_record, identity, expected_attributes, expected_items, *, scene_id=80, nearby_npcs=0,
                 tutorial_step=None, trial_unit=None, starter_reference=None, expected_equipment=None,
                 restored_skills=None, restored_shortcuts=None, trial_completed=False, fresh_role=None):
    digest = hashlib.md5(b"pw", usedforsecurity=False).hexdigest()
    login, = client.request(wire.encode_gms_login_req("gwbot1", digest))
    check(wire.decode_gms_login_reply(login)["result_code"] == 1, "original login failed")
    if fresh_role is not None:
        name, career, model, save_path = fresh_role
        empty, = client.request(b"\x04\x01")
        check(wire.decode_gms_charinfo_reply(empty) == {"result_code": 0, "character_id": 0}
              and not save_path.exists(), "new-role replay did not begin with an empty slot")
        encoded_name = name.encode("gbk")
        request = b"\x04\x03" + bytes([len(encoded_name)]) + encoded_name + struct.pack("<BHHB", career, model, 0, 1)
        created, created_preview = client.request(request, 2)
        check(created == b"\x70\x04\x03\x00" and name_record in created_preview and save_path.is_file(),
              "creating the new role did not return a preview and save")
        new_save = save_path.read_bytes()
        new_role = decode_player_save(new_save, include_character_name=True)
        check(new_role["identity"] == identity and new_role["safe_fields"]["character_name"] == name
              and new_role["safe_fields"]["scene_id"] == scene_id
              and read_player_attributes(new_save) == {0: model, 1: 0, 42: career, 58: 1, 59: 1}
              and not read_player_items(new_save) and not read_player_skills(new_save)
              and not read_player_quest_units(new_save),
              "new role did not start with the expected level-zero state")
    record, done = client.request(b"\x04\x01", 2)
    check(record.startswith(b"\x70\x04\x00\x00") and name_record in record
          and wire.decode_gms_charinfo_reply(done)["character_id"] == 90001,
          "the saved role was not sent before the list completion")
    preview = record[12:] + b"\xff"
    check(decode_player_save(preview)["identity"] == identity and len(read_player_attributes(preview)) == 96
          and not read_player_items(preview) and not read_player_quest_units(preview)
          and not read_player_skills(preview) and not read_player_shortcut_properties(preview),
          "the character-list preview included world state or omitted the native display fields")
    verify_reply, = client.request(b"\x18")
    transaction = wire.decode_gms_start_verify(verify_reply)["transaction_id"]
    selected, = client.request(wire.encode_gms_select_char_req(90001))
    check(wire.decode_gms_select_char_reply(selected) == {"result_code": 0, "character_id": 90001},
          "original character selection failed")
    line, = client.request(b"\x08\x01")
    check(line == b"\x70\x08\x01", "ordinary-line selection failed")
    count = len(expected_attributes)
    tutorial = tutorial_step is not None
    initial_boxes = {1: 30, 2: 30, 3: 30, 6: 30, 8: 6, 9: 22, 10: 18}
    grants = starter_reference["grants"] if starter_reference else []
    learned = starter_reference.get("initial_skills", [4001, 4007, 15]) if grants else []
    shortcuts = starter_reference["initial_shortcuts"] if grants else []
    starter_count = (len(learned) + len(shortcuts) + 4 + len(initial_boxes) + 2 * len(grants)
                     + sum(item["grant_position"] != item["final_position"] for item in grants) + 2
                     if grants else 0)
    messages = client.request(wire.encode_gms_confirm_start_req(transaction),
                              5 + count + 2 * nearby_npcs + tutorial + starter_count)
    load = messages[0]
    attributes = messages[1:count + 1]
    scene, own, flag, result, *nearby = messages[count + 1 + starter_count:]
    if grants:
        sequence = iter(messages[count + 1:count + 1 + starter_count])
        for skill in learned:
            check(next(sequence) == struct.pack("<BBBHHH52x", 0x70, 0xBA, 0x0D, skill, 1, 0),
                  "first-entry skill grant differs from the native reference")
        for entry in shortcuts:
            check(next(sequence) == struct.pack("<BBBHHH52x", 0x70, 0xBA, 0x13, *entry),
                  "first-entry shortcut differs from the native reference")
        for index in range(298, 302):
            check(next(sequence) == struct.pack("<BBBHB", 0x70, 0xB7, 5, index, 1), "initial costume flag mismatch")
        for box, size in initial_boxes.items():
            check(next(sequence) == struct.pack("<BBBHB", 0x70, 0xB7, 7, box, size), "initial box size mismatch")
        for item in grants:
            add, notice = next(sequence), next(sequence)
            key, initial, final = (item[field] for field in ("template_id", "grant_position", "final_position"))
            expected = (key, initial, item["wear"], item["max_wear"], item["quantity"])
            check(len(add) == 127 and add[:3] == b"\x70\xcc\x00"
                  and struct.unpack_from("<5H", add, 4) == expected and bool(add[14] & 8) == item["bound"],
                  "the starter grant differs from the native reference")
            check(notice == struct.pack("<BBBHHB", 0x70, 0xCC, 4, key, 1, 1), "starter acquisition notice mismatch")
            if initial != final:
                check(next(sequence) == struct.pack("<BBBHH", 0x70, 0xCC, 3, initial, final),
                      "starter equipment move mismatch")
            if final in (1820, 1821):
                check(next(sequence) == struct.pack("<BBBHB", 0x70, 0xB7, 7, final - 1816, 24),
                      "starter pack capacity mismatch")
    check(all(len(packet) == 8 and packet[:2] == b"\x70\xb6" for packet in attributes),
          "expected native player attribute updates between load and scene init")
    check([struct.unpack_from("<Hi", packet, 2) for packet in attributes] == sorted(expected_attributes.items()),
          "native character attribute updates did not match the saved values")
    check(wire.decode_gms_start_result(result)["success"]
          and [item[:2] for item in (load, scene, own, flag)] ==
          [b"\x70\xc9", b"\x70\xca", b"\x70\xb4", b"\x70\x85"],
          "world entry messages were incomplete or out of order")
    projection = decode_player_save(load[9:] + b"\xff")
    check(load[:4] == b"\x70\xc9\x00\x01", "normal STARTGAME did not carry native load mode 1")
    check(name_record in load[9:] and projection["identity"] == identity,
          "load-data AUTO stream disagrees with the selected character")
    check(read_player_items(load[9:], frame_bounded=True) == expected_items,
          "load-data item records disagree with the selected character's save")
    if restored_skills is not None:
        check(read_player_skills(load[9:], frame_bounded=True) == restored_skills, "learned skills were not restored")
    if restored_shortcuts is not None:
        check(read_player_shortcut_properties(load[9:], frame_bounded=True) == restored_shortcuts,
              "shortcut arrays were not restored in the entry snapshot")
    check(own[8] == 1, ("default base movement should be run with no temporary action", own[8]))
    if expected_equipment is not None:
        check(struct.unpack_from("<8H", own, 0x4D) == tuple(expected_equipment),
              "player create appearance differs from the native reference")
    check(scene[:3] == b"\x70\xca\x00" and struct.unpack_from("<H", scene, 3)[0] == scene_id,
          f"the client was not sent scene {scene_id}")
    if tutorial:
        movie = nearby.pop()
        check(movie == bytes.fromhex("70bada5904") + bytes(56), "scene entry must request movie 1113")
        flags = read_player_dword_flags(load[9:] + b"\xff")
        check(flags.get(55, 0) == tutorial_step, "saved novice tutorial step did not reach the load message")
        save = load[9:] + b"\xff"
        check(read_player_quest_status(save, 2400) == int(trial_completed or trial_unit is not None),
              "saved welcome quest status did not reach the load message")
        check(read_player_quest_status(save, 2401) == (1 if trial_completed else 2 if trial_unit is not None else 0)
              and read_player_quest_units(save).get(2401) == trial_unit,
              "saved active trial quest did not reach the load message")
    return tuple(projection["safe_fields"][f"last_pos_{axis}"] for axis in "xyz"), nearby


def check_buzhoushan_npcs(nearby):
    templates = {}
    for create, flag in zip(nearby[::2], nearby[1::2]):
        check(len(create) == 112 and create.startswith(b"\x70\xb4") and not create[6] & 1,
              "expected a native NPC create")
        object_id, template = struct.unpack_from("<HH", create, 2)
        check(flag[:5] == b"\x70\x85" + struct.pack("<H", object_id) + b"\x22",
              "NPC flag is missing or refers to a different object")
        check(create[10:13] == b"\x64\x32\x00", "unexpected initial NPC status ratios")
        name = create[45:77].split(b"\0", 1)[0].decode("gb18030")
        templates.setdefault(template, set()).add((name, create[9]))
    expected = {7000: {("九天玄女", 40)}, 24950: {("天晶石", 1)}, 24972: {("天晶石", 1)}}
    check(templates == expected, f"unexpected nearby NPC templates, names or levels: {templates}")
    return {template: {"name": name, "level": level}
            for template, ((name, level),) in sorted(templates.items())}


def teacher_reply(body):
    # Finishing the walk can stream new NPCs after the teacher prompt.
    # Keep unknown packets and every quest packet in the strict reply checks.
    return not ((len(body) == 112 and body[:2] == b"\x70\xb4")
                or (len(body) == 19 and body[:2] == b"\x70\x85" and body[4] == 0x22)
                or (len(body) == 5 and body[:2] == b"\x70\x80" and body[4] == 2)
                or (len(body) == 33 and body[:2] == b"\x70\xbc")
                or (len(body) == 6 and body[:3] == b"\x70\xd0\0" and body[5] == 2))


def nearest_trial_crystal(nearby, teacher):
    origins = [struct.unpack_from("<H", packet, 2) + struct.unpack_from("<fffQ", packet, 13)
               for packet in nearby[::2] if struct.unpack_from("<H", packet, 4)[0] == 24972]
    return min(origins, key=lambda row: (row[1] - teacher[0])**2 + (row[3] - teacher[2])**2)


def check_ground_move(client, actor, x, z):
    packet, = client.receive(1, accept=lambda b: b[:2] == b"\x70\x81")
    check(packet[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 0x81)
          and packet[5:9] + packet[13:17] == struct.pack("<ff", x, z)
          and struct.unpack_from("<Q", packet, 17)[0] != 0
          and packet[25:] in (struct.pack("<f", 0.09), struct.pack("<f", 0.07)),
          "manual move did not announce a ground destination and speed")


def separate_fight_packets(frames, actor, states):
    prefix = struct.pack("<BBHB", 0x70, 0x85, actor, 1)
    fight = [body for body in frames if body.startswith(prefix)]
    check(fight == [prefix + struct.pack("<H12x", state) for state in states],
          "player fight status differed from the committed impacts")
    return [body for body in frames if not body.startswith(prefix)]


def lightning_damage(packet, target):
    # 22 base, 100..119 luck, 416 basis points of resistance.
    return packet in {struct.pack("<BBHIB", 0x70, 0x91, target, (22 * luck // 100) * 9584 // 10000, 5)
                      for luck in range(100, 120)}


def replay_crystal_before_trial(client, save_path, nearby, teacher, actor, *, rust_fight=False):
    target, *_ = nearest_trial_crystal(nearby, teacher)
    before = save_path.read_bytes()
    mana_cap = read_player_attributes(before)[8]
    # The first lightning can straddle a recovery pulse between payment and
    # the first hostile impact. Keep the debit and both fight transitions.
    restored = (struct.pack("<BBHi", 0x70, 0xB6, 8, mana_cap),
                struct.pack("<BBHBH12x", 0x70, 0x85, actor, 9, 100))
    request = struct.pack("<BBHH22xfffQI", 0x4A, 2, 4001, target, *teacher, 17)
    client.request(request, 0, route=wire.ROUTE_CURRENT_GZS)
    frames = client.receive(
        12 if rust_fight else 10,
        accept=lambda b: (b not in restored and b[:2] in (
            b"\x70\x81", b"\x70\x83", b"\x70\x85", b"\x70\x91", b"\x70\xb6", b"\x70\x86", b"\x70\x80"))
        or (b[:2] == b"\x70\x88" and b[8] == 0)
        or b[:3] == b"\x70\xbf\x01")
    stop, facing, cooldown, start, mana, health, damage, death, untarget, corpse = separate_fight_packets(
        frames, actor, (1, 0) if rust_fight else ())
    check(stop[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 8)
          and facing[:4] == struct.pack("<BBH", 0x70, 0x83, actor)
          and start[:9] == struct.pack("<BBHHHB", 0x70, 0x88, actor, 4001, target, 0)
          and struct.unpack_from("<H", start, 13)[0] == (struct.unpack_from("<H", facing, 4)[0] & 0x7fff)
          and cooldown[:5] == bytes.fromhex("70bf011400")
          and health[:7] == struct.pack("<BBHBH", 0x70, 0x85, target, 8, 0)
          and lightning_damage(damage, target)
          and death[:7] == struct.pack("<BBHBH", 0x70, 0x85, target, 1, 0)
          and untarget == struct.pack("<BBHH", 0x70, 0x86, target, 0)
          and corpse == struct.pack("<BBHB", 0x70, 0x80, target, 1)
          and mana == struct.pack("<BBHi", 0x70, 0xB6, 8, read_player_attributes(before)[8] - 13),
          "lightning did not kill the crystal before the quest")
    checkpoint = save_path.read_bytes()
    check(read_player_quest_status(checkpoint, 2401) == 0 and 2401 not in read_player_quest_units(checkpoint),
          "combat before accepting the quest changed its state")
    check_crystal_respawn(client, target, nearby)
    check(read_player_attributes(save_path.read_bytes())[8] == mana_cap, "missing first mana recovery")


def check_crystal_respawn(client, target, nearby):
    removed, status, recreated, attacker, flag = client.receive(
        5, timeout=13, accept=lambda b: b[:2] in (b"\x70\x80", b"\x70\xb4", b"\x70\x8d", b"\x70\x8e", b"\x70\x98")
        or (b[:2] == b"\x70\x85" and b[4] == 0x22))
    successor, = struct.unpack_from("<H", recreated, 2)
    check(removed == struct.pack("<BBHB", 0x70, 0x80, target, 2)
          and successor not in {struct.unpack_from("<H", p, 2)[0] for p in nearby[::2]}
          and status == struct.pack("<BBH9x", 0x70, 0x8E, successor)
          and recreated[:6] == struct.pack("<BBHH", 0x70, 0xB4, successor, 24972)
          and attacker == struct.pack("<BBH32x", 0x70, 0x98, successor)
          and recreated[10] & 127 == 100 and flag[:5] == struct.pack("<BBHB", 0x70, 0x85, successor, 0x22),
          "corpse removal or fresh crystal identity and health differed")
    index = next(i for i in range(0, len(nearby), 2) if struct.unpack_from("<H", nearby[i], 2)[0] == target)
    nearby[index:index + 2] = [recreated, flag]


def replay_crystal_trial(client, gateway, status, save_path, nearby, teacher, actor, *, rust_fight=False):
    target, x, y, z, nav = nearest_trial_crystal(nearby, teacher)
    base = read_player_attributes(save_path.read_bytes())
    def cast(skill, mode, group):
        request = struct.pack("<BBHH22xfffQI", 0x4A, 2, skill, target, *teacher, 17)
        client.request(request, 0, route=wire.ROUTE_CURRENT_GZS)
        stop, facing, cooldown, start = client.receive(4, accept=lambda b: b[:2] in (b"\x70\x81", b"\x70\x83", b"\x70\x88")
                                                or b[:3] == b"\x70\xbf\x01")
        check(stop[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 8)
              and facing[:4] == struct.pack("<BBH", 0x70, 0x83, actor)
              and struct.unpack_from("<H", facing, 4)[0] & 0x8000
              and struct.unpack_from("<H", start, 13)[0] == (struct.unpack_from("<H", facing, 4)[0] & 0x7fff)
              and cooldown == struct.pack("<BBB H II", 0x70, 0xBF, 1, group, 1, 1)
              and start[:9] == struct.pack("<BBHHHB", 0x70, 0x88, actor, skill, target, mode)
              and len(start) == 31, "cast facing, cooldown, or envelope differed")

    initial_save = save_path.read_bytes()
    cast(4007, 2, 8706)
    cast_seen_at = time.monotonic()
    frames = client.receive(4 if rust_fight else 3, accept=lambda b: b[:3] == b"\x70\xbf\x00"
                            or b[:2] in (b"\x70\x85", b"\x70\x91"))
    cooling, partial, hit = separate_fight_packets(frames, actor, (1,) if rust_fight else ())
    check(time.monotonic() - cast_seen_at >= 0.9
          and cooling == struct.pack("<BBB H II", 0x70, 0xBF, 0, 8706, 0, 0)
          and (partial, hit) in {
              (struct.pack("<BBHBHHHII", 0x70, 0x85, target, 8, ratio, 0, 0, 0, 0),
               struct.pack("<BBHIB", 0x70, 0x91, target, damage, 5))
              for damage, ratio in ((5, 54), (6, 45))}
          and save_path.read_bytes() == initial_save, "basic attack hit early or did not show the expected damage")
    client.request(b"\x49\x00\x00", 0, route=wire.ROUTE_CURRENT_GZS)
    stopped, = client.receive(1, accept=lambda b: b[:2] == b"\x70\x86")
    check(stopped == struct.pack("<BBHH", 0x70, 0x86, actor, 0), "clearing the attack target was ignored")
    cast(4001, 0, 20)
    cast_seen_at = time.monotonic()
    mana, = client.receive(1, accept=lambda b: b[:2] in (b"\x70\x85", b"\x70\x91", b"\x70\xb6"))
    check(mana == struct.pack("<BBHi", 0x70, 0xB6, 8, base[8] - 13)
          and read_player_quest_units(save_path.read_bytes())[2401][5] == 0,
          "lightning applied damage before the projectile was launched")
    frames = client.receive(8 if rust_fight else 7,
                            accept=lambda b: b[:2] in (b"\x70\x85", b"\x70\x91", b"\x70\x8d", b"\x70\xb7",
                                                       b"\x70\x86", b"\x70\x80"))
    empty_health, hit, dead, untarget, corpse, loot_flag, objective = separate_fight_packets(
        frames, actor, (0,) if rust_fight else ())
    check(time.monotonic() - cast_seen_at >= 2.5
          and empty_health == struct.pack("<BBHBHHHII", 0x70, 0x85, target, 8, 0, 0, 0, 0, 0)
          and lightning_damage(hit, target)
          and dead[:7] == struct.pack("<BBHBH", 0x70, 0x85, target, 1, 0)
          and untarget == struct.pack("<BBHH", 0x70, 0x86, target, 0)
          and corpse == struct.pack("<BBHB", 0x70, 0x80, target, 1)
          and loot_flag == struct.pack("<BBHB3sH", 0x70, 0x8D, target, 0, b"\x01\x00\x00", 880)
          and objective == bytes.fromhex("70b70c61090100"), "lightning hit or objective update differed")
    check(read_player_quest_units(save_path.read_bytes())[2401][5] == 1, "crystal progress was not saved")
    if not rust_fight:
        client.request(wire.encode_world_move(x, y, z, nav), 0, route=wire.ROUTE_CURRENT_GZS)
        wait_for_status(status, gateway,
                        lambda data: data["gateway_snapshot"]["sessions"][0]["moves_applied"] >= 3, 6)
    client.request(struct.pack("<BBH24x", 0x4A, 7, target), 0, route=wire.ROUTE_CURRENT_GZS)
    if rust_fight:
        sync, stop, move, arrived = client.receive(4, timeout=12, accept=lambda b: b[:2] in (b"\x70\x81", b"\x70\x87"))
        end_x, _, end_z = struct.unpack_from("<fff", move, 5)
        check(sync[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 8)
              and stop[:4] == struct.pack("<BBH", 0x70, 0x87, actor)
              and move[:5] == struct.pack("<BBHB", 0x70, 0x81, actor, 1)
              and abs(math.hypot(x - end_x, z - end_z) - .401) < .0002
              and arrived[:5] == sync[:5] and arrived[5:9] + arrived[13:17] == move[5:9] + move[13:17],
              "loot approach did not reach the requested corpse")
    dialog, facing, pickup = client.receive(3, accept=lambda b: b[:3] == b"\x70\xba\x07"
                                          or b[:2] in (b"\x70\x83", b"\x70\x88"))
    check(struct.unpack_from("<H", dialog, 3)[0] == target
          and pickup[:9] == struct.pack("<BBHHHB", 0x70, 0x88, actor, 18, 0, 0)
          and facing[:4] == struct.pack("<BBH", 0x70, 0x83, actor), "native pickup action differed")
    client.request(bytes.fromhex("290e00000000000000"), 0, route=wire.ROUTE_CURRENT_GZS)
    give, notice, text, clear = client.receive(4, accept=lambda b: b[:2] in (b"\x70\xcc", b"\x70\xff", b"\x70\x8d"))
    check(struct.unpack_from("<5H", give, 4) == (880, 600, 0, 0, 1)
          and notice == bytes.fromhex("70cc047003010003")
          and text == bytes.fromhex("70ff060401f50300000302c4fa01700300000101000000")
          and clear == struct.pack("<BBHB3sH", 0x70, 0x8D, target, 0, bytes(3), 0), "crystal loot differed")
    check_crystal_respawn(client, target, nearby)
    client.request(wire.encode_world_move(*teacher), 0, route=wire.ROUTE_CURRENT_GZS)
    if rust_fight:
        check_ground_move(client, actor, teacher[0], teacher[2])
    snapshot = wait_for_status(status, gateway,
                               lambda data: data["gateway_snapshot"]["sessions"][0]["moves_applied"] >= (3 if rust_fight else 4),
                               12)["gateway_snapshot"]
    command = bytes.fromhex("290661090000000000")
    client.request(command, 0, route=wire.ROUTE_CURRENT_GZS)
    responses = client.receive(8, accept=lambda b: b[:2] not in (b"\x70\xb4", b"\x70\x80", b"\x70\x85",
                                                                 b"\x70\xbc", b"\x70\xbf", b"\x70\xd0"))
    reward = base.get(41, 0) + 50
    check(responses[:4] == [bytes.fromhex("70cb076109ff"), bytes.fromhex("70cc015802"),
                           bytes.fromhex("70cc057003010003"), struct.pack("<BBHi", 0x70, 0xB6, 41, reward)]
          and bytes.fromhex("70b704610901") in responses,
          f"trial completion or experience differed: {[entry[:8].hex() for entry in responses]}")
    completed = save_path.read_bytes()
    check(read_player_attributes(completed)[41] == reward and read_player_dword_flags(completed)[55] == 7
          and read_player_quest_status(completed, 2401) == 1 and 2401 not in read_player_quest_units(completed)
          and not any(item["template_id"] == 880 for item in read_player_items(completed).values()),
          "trial completion did not persist the final task and item state")
    deadline = time.monotonic() + 3
    while client.active_cooldowns:
        check(time.monotonic() < deadline, "trial cooldowns did not finish before inventory verification")
        client._receive_frame()
    check(read_player_attributes(completed)[8] == base[8], "mana was not restored after leaving combat")
    return snapshot, {8: base[8], 41: reward}


def verify(archive, source_save, *, buzhoushan=False, starter_reference=None, expected_equipment=None,
           check_trial_combat=False, create_fresh=False, rust_position_worker=None):
    check(not create_fresh or (buzhoushan and starter_reference),
          "new-role replay requires Buzhoushan and a starter reference")
    check(rust_position_worker is None or buzhoushan, "Rust location replay requires scene 133")
    source = source_save.read_bytes()
    saved = decode_player_save(source, include_character_name=True)
    identity = {"only_id": 90001, "account_id": 7001}
    name = saved["safe_fields"].get("character_name")
    check(saved["identity"] == identity and name, "expected a named save for the isolated character 90001")
    utf8_name = name.encode("utf-8")
    name_record = b"\x01\x07\x00" + wire.encode_vn2(len(utf8_name)) + utf8_name
    scene_id = 133 if buzhoushan else 80
    scene_folder = "fb_buzhoushan09" if buzhoushan else "fb_xiaosangcun"
    initial_npc_count = 16 if buzhoushan else 0
    direct_quest_request = bytes.fromhex("29 06 60 09 00 00 00 00 00")
    initial_balance = read_player_attributes(source).get(75, 0)
    expected_items = read_player_items(source)
    mount, _ = open_configured_world(archive, ("mb",), service="world")
    with mount as resources:
        sync_rules = TableSet.load(resources, "mb", (22,)).manager.table(22)
        base_attributes = {58: 1, 59: 1} if create_fresh else read_player_attributes(source)
        expected_attributes = {index: value for index, value in base_attributes.items()
                               if int(sync_rules.row(index).cells[2] or "0")}
    if not create_fresh:
        check(expected_attributes.get(1) == saved["safe_atbs"].get("1") and 1 in expected_attributes,
              "expected the named role's saved level to be eligible for client sync")
    with tempfile.TemporaryDirectory(prefix="original-client-entry-") as temp:
        root = Path(temp)
        resources = root / "data.tar.gz"
        release = root / "world-resources.pyz"
        status = root / "live.json"
        save_dir = root / "saves"
        save_dir.mkdir()
        copied_save = save_dir / "90001.v11.bin"
        entry_source = source
        if starter_reference:
            check(buzhoushan and not expected_items, "starter replay requires a clean Buzhoushan save")
            for index, field in ((0, "model"), (42, "career")):
                expected_attributes[index] = starter_reference[field]
            expected_attributes.update({int(index): value
                                        for index, value in starter_reference["initial_attributes"].items()})
        fresh_role = None
        if create_fresh:
            initial_balance = 0
            fresh_role = (name, starter_reference["career"], starter_reference["model"], copied_save)
        else:
            if starter_reference:
                for index, value in ((0, starter_reference["model"]), (42, starter_reference["career"]), (1, 0)):
                    entry_source = update_player_attribute(entry_source, index, value)
            copied_save.write_bytes(relocate_player_save(entry_source, scene_id=80, gzs_index=1,
                                                         position_xyz=(2456.36, 14.0, 1339.14))
                                   if buzhoushan else entry_source)
        make_configured_archive(archive, resources, [], {}, extra_scene_folders=[scene_folder])
        package = build_release(release, root / "repeat.pyz")
        launch = [*ISOLATED_PYTHON, "-X", "utf8", release.name, resources.name, "serve-gateway",
                  "--from-config", "--service", "world", "--scene-id", str(scene_id), "--initialize-scene",
                  "--port", "0", "--line-port", "0",
                  "--preview-world-entry", "--save-dir", str(save_dir), "--status-file", str(status),
                  "--max-seconds", "180"]
        if buzhoushan:
            launch += ["--preview-sight-radius", "16"]
        else:
            launch += ["--spawn-xz", "2456.36", "1339.14"]
        if rust_position_worker is not None:
            launch += ["--rust-position-worker", str(rust_position_worker.resolve()),
                       "--rust-position-journal", str(root / "location.journal")]
        bag_moves = []
        restored_equipment = expected_equipment
        staff_check = None
        gift_grants = []
        trial_atbs = {}
        trial_step = 5
        restored_skills = None
        expected_shortcuts = None
        with running_gateway(launch, root, status) as (client, gateway):
            initial_load_xyz, nearby = replay_entry(client, name_record, identity, expected_attributes, expected_items,
                                                    scene_id=scene_id, nearby_npcs=initial_npc_count,
                                                    tutorial_step=0 if buzhoushan else None,
                                                    starter_reference=starter_reference,
                                                    expected_equipment=expected_equipment, fresh_role=fresh_role)
            if starter_reference:
                checkpoint = copied_save.read_bytes()
                expected_items = read_player_items(checkpoint)
                expected_slots = {g["final_position"]: g["template_id"] for g in starter_reference["grants"]}
                check({item["position_code"]: item["template_id"] for item in expected_items.values()} == expected_slots
                      and all(read_player_attributes(checkpoint).get(int(index), 0) == value
                              for index, value in starter_reference["initial_attributes"].items())
                      and read_player_byte_flags(checkpoint).get(4) == read_player_byte_flags(checkpoint).get(5) == 24,
                      "first-entry checkpoint did not preserve level, slots and pack capacities")
                restored_skills = dict.fromkeys(starter_reference.get("initial_skills", [4001, 4007, 15]), 1)
                check(read_player_skills(checkpoint) == restored_skills, "first-entry skills were not saved")
                expected_shortcuts = {22: {slot: kind for slot, kind, _ in starter_reference["initial_shortcuts"]},
                                      23: {slot: action for slot, _, action in starter_reference["initial_shortcuts"]}}
                check(read_player_shortcut_properties(checkpoint) == expected_shortcuts,
                      "first-entry shortcut arrays were not saved")
            npc_templates = check_buzhoushan_npcs(nearby) if buzhoushan else {}
            if buzhoushan:
                entered_at = time.monotonic()
                welcome, tutorial, flag, movement = client.receive(4)
                check(time.monotonic() - entered_at >= 4.5, "tutorial ran before its five-second delay")
                check(welcome == bytes.fromhex("70ff090201ec1300000100000000")
                      and tutorial == b"\x70\xba\x32" + bytes(58)
                      and flag == bytes.fromhex("70b714370001000000")
                      and movement == b"\x70\xba\x32\x01" + bytes(57),
                      "expected welcome 5100, tutorial UI, and the movement step")
                client.request(direct_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
            entered = wait_for_status(status, gateway, lambda data: data["gateway_snapshot"]["world"]["members"], 6)
            before, = entered["gateway_snapshot"]["world"]["members"]
            if buzhoushan:
                platform = (660.330017, 348.608307, 463.841003)
                check(tuple(before["xyz"]) == initial_load_xyz
                      and all(abs(actual - expected) < 0.001 for actual, expected in zip(initial_load_xyz, platform)),
                      f"first entry did not use the playerbegin mesh: {initial_load_xyz}")
            target_x, target_z = (661.074768, 463.137878) if buzhoushan else (2460.75, 1343.25)
            if abs(before["xyz"][0] - target_x) < 0.001 and abs(before["xyz"][2] - target_z) < 0.001:
                target_x, target_z = 2456.75, 1339.25
            nav_id = 0x2220000000000112 if buzhoushan else (1 << 63) | 1
            client.request(wire.encode_world_move(target_x, 0, target_z, nav_id), 0,
                           route=wire.ROUTE_CURRENT_GZS)
            if rust_position_worker is not None:
                check_ground_move(client, before["object_auto_id"], target_x, target_z)
                partial = wait_for_status(status, gateway, lambda data: any(
                    0 < session["rust_position"]["revision"] and session["moves_applied"] == 0
                    for session in data["gateway_snapshot"]["sessions"]), 6)["gateway_snapshot"]
                intermediate = partial["sessions"][0]["rust_position"]["xyz"]
                check(intermediate == partial["world"]["members"][0]["xyz"]
                      and 0 < (intermediate[0] - before["xyz"][0]) / (target_x - before["xyz"][0]) < 1,
                      "the first movement skipped the intermediate ground position")
            snapshot = wait_for_status(status, gateway, lambda data: any(
                session["moves_applied"] for session in data["gateway_snapshot"]["sessions"]), 6)["gateway_snapshot"]
            after, = snapshot["world"]["members"]
            if rust_position_worker is not None:
                location = snapshot["sessions"][0]["rust_position"]
                check(location["generation"] == 1 and location["revision"] == 3
                      and location["xyz"] == after["xyz"], "Rust did not accept the first movement")
            check(before["character_id"] == after["character_id"] == 90001
                  and before["object_auto_id"] == after["object_auto_id"]
                  and before["xyz"] != after["xyz"], "movement did not update the entered world member")
            if buzhoushan:
                expected_xyz = (661.074768, 348.606812, 463.137878)
                check(all(abs(actual - expected) < 0.001 for actual, expected in zip(after["xyz"], expected_xyz)),
                      f"movement did not retain the expected mesh elevation and location: {after['xyz']}")
                teacher, = [packet for packet in nearby[::2] if struct.unpack_from("<H", packet, 4)[0] == 7000]
                teacher_x, teacher_y, teacher_z, teacher_nav = struct.unpack_from("<fffQ", teacher, 13)
                client.request(wire.encode_world_move(teacher_x, teacher_y, teacher_z, teacher_nav),
                               0, route=wire.ROUTE_CURRENT_GZS)
                if rust_position_worker is not None:
                    check_ground_move(client, after["object_auto_id"], teacher_x, teacher_z)
                flag, prompt = client.receive(2, accept=lambda packet: packet[:3] in
                                              (b"\x70\xba\x32", b"\x70\xb7\x14"))
                check(flag == bytes.fromhex("70b714370002000000")
                      and prompt == b"\x70\xba\x32\x02" + bytes(57),
                      "approaching the registered teacher did not open the direct-quest prompt")
                teacher_id, = struct.unpack_from("<H", teacher, 2)
                talk = struct.pack("<BBH4xfffQ", 0x4A, 1, teacher_id, teacher_x, teacher_y, teacher_z, teacher_nav)
                client.request(talk, 0, route=wire.ROUTE_CURRENT_GZS)
                dialog, = client.receive(1, accept=teacher_reply)
                check(dialog[:9] == struct.pack("<BBBHHH", 0x70, 0xBA, 4, 3, 291, teacher_id),
                      "talking to the registered teacher did not open the NPC dialog")
                client.request(b"\x47\x06", 0, route=wire.ROUTE_CURRENT_GZS)
                movement_method, = client.receive(1, accept=teacher_reply)
                check(len(movement_method) == 5 and movement_method[:2] == b"\x70\x84"
                      and movement_method[-1] == 6, "movement-method acknowledgement missing")
                snapshot = wait_for_status(status, gateway, lambda data: any(
                    session["moves_applied"] >= 2 for session in data["gateway_snapshot"]["sessions"]),
                    6)["gateway_snapshot"]
                after, = snapshot["world"]["members"]
                check(all(abs(a - b) < 0.01 for a, b in zip(after["xyz"], (teacher_x, teacher_y, teacher_z))),
                      "teacher movement position differed")
                before_request = copied_save.read_bytes()
                check(read_player_quest_status(before_request, 2400) == 0
                      and read_player_attributes(before_request).get(75, 0) == initial_balance,
                      "the out-of-range request completed the quest")
                trial_quest_request = bytes.fromhex("290261090000000000")
                client.request(trial_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                client.request(direct_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                client.request(direct_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                award, notice, complete, quest_flag, progress, camera = client.receive(6, accept=teacher_reply)
                check(award == struct.pack("<BBHi", 0x70, 0xB6, 75, initial_balance + 100)
                      and notice == bytes.fromhex("70ff0302017c1000000164000000")
                      and complete == bytes.fromhex("70ba0160090700") + bytes(54)
                      and quest_flag == bytes.fromhex("70b704600901")
                      and progress == bytes.fromhex("70b714370003000000")
                      and camera == bytes.fromhex("70ba320300") + bytes(56),
                      "welcome quest completion packets differed from the reference "
                      + repr([p.hex() for p in (award, notice, complete, quest_flag, progress, camera)]))
                checkpoint = copied_save.read_bytes()
                check(read_player_quest_status(checkpoint, 2400) == 1
                      and read_player_attributes(checkpoint)[75] == initial_balance + 100
                      and read_player_dword_flags(checkpoint)[55] == 3,
                      "quest completion, reward, and tutorial progress were not saved together")
                check(read_player_quest_status(checkpoint, 2401) == 0
                      and 2401 not in read_player_quest_units(checkpoint),
                      "the trial quest was accepted before its prerequisite")
                if check_trial_combat:
                    replay_crystal_before_trial(client, copied_save, nearby,
                                               (teacher_x, teacher_y, teacher_z, teacher_nav), after["object_auto_id"],
                                               rust_fight=rust_position_worker is not None)
                client.request(trial_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                client.request(trial_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                add, notice, quest_flag, progress, guidance = client.receive(5)
                check(add == bytes.fromhex("70cb07610900")
                      and notice == bytes.fromhex("70ba01610906000000") + bytes(52)
                      and quest_flag == bytes.fromhex("70b704610902")
                      and progress == bytes.fromhex("70b714370005000000")
                      and guidance == bytes.fromhex("70ba320500") + bytes(56),
                      "trial-quest acceptance packets differed from the reference")
                checkpoint = copied_save.read_bytes()
                trial_unit = read_player_quest_units(checkpoint).get(2401)
                check(trial_unit is not None and trial_unit[:3] == (0, 0, 2401)
                      and trial_unit[3] != 0 and trial_unit[4:] == (0, 0, 0, 0)
                      and read_player_quest_status(checkpoint, 2400) == 1
                      and read_player_quest_status(checkpoint, 2401) == 2
                      and read_player_dword_flags(checkpoint)[55] == 5
                      and read_player_attributes(checkpoint)[75] == initial_balance + 100,
                      "trial quest record, status, and step were not saved together")
                if check_trial_combat:
                    snapshot, trial_atbs = replay_crystal_trial(client, gateway, status, copied_save, nearby,
                                                               (teacher_x, teacher_y, teacher_z, teacher_nav),
                                                               after["object_auto_id"],
                                                               rust_fight=rust_position_worker is not None)
                    after, = snapshot["world"]["members"]
                    trial_unit = None
                    trial_step = 7
            if starter_reference:
                expected_items, bag_moves = replay_bag_moves(client, copied_save, expected_items)
            if expected_equipment is not None:
                replay_avatar_toggle(client, copied_save, after["object_auto_id"], enabled=False, model=0)
                wait_for_status(status, gateway, lambda s: s["gateway_snapshot"]["sessions"][0]
                                ["equipment_flat_atbs"].get("14") == 6, 6)
                expected_items = replay_staff_move(client, copied_save, after["object_auto_id"], expected_items,
                                                   equipping=False)
                wait_for_status(status, gateway, lambda s: s["gateway_snapshot"]["sessions"][0]
                                ["equipment_flat_atbs"].get("14") == 0, 6)
                restored_equipment = [0, *expected_equipment[1:]]
                restored_equipment[5] = 65535
                expected_items, gift_grants = replay_gift_box(
                    client, copied_save, expected_items,
                    actor=after["object_auto_id"] if rust_position_worker is not None else None,
                )
            leave, = client.request(wire.encode_world_return_to_selection(12), route=wire.ROUTE_CURRENT_GZS)
            check(wire.decode_gms_endgame_reply(leave)["success"], "return to selection failed")
            persisted_blob = copied_save.read_bytes()
            check(read_player_items(persisted_blob) == expected_items, "saving on exit changed the item records")
            persisted = decode_player_save(persisted_blob)["safe_fields"]
            if buzhoushan:
                check(read_player_dword_flags(persisted_blob).get(55) == trial_step, "tutorial step was not persisted")
            saved_xyz = tuple(persisted[f"last_pos_{axis}"] for axis in "xyz")
            expected_xyz = struct.unpack("<fff", struct.pack("<fff", *after["xyz"]))
            check(persisted["scene_id"] == scene_id and saved_xyz == expected_xyz,
                  "the isolated save did not retain the scene and float32 position")
            first_pid = gateway.pid

        if rust_position_worker is not None:
            check(saved_xyz != initial_load_xyz, "location replay needs a distinct saved point")
            # Leave all non-location v11 fields intact, but make the legacy location stale.
            copied_save.write_bytes(relocate_player_save(
                persisted_blob, scene_id=scene_id, gzs_index=1, position_xyz=initial_load_xyz,
            ))

        with running_gateway(launch, root, status) as (client, gateway):
            restart_attributes = {**expected_attributes, 75: initial_balance + 100, **trial_atbs} if buzhoushan else expected_attributes
            loaded_xyz, _ = replay_entry(client, name_record, identity, restart_attributes, expected_items, scene_id=scene_id,
                                         nearby_npcs=len(snapshot["preview_sight"][str(identity["only_id"])])
                                         if buzhoushan else 0, tutorial_step=trial_step if buzhoushan else None,
                                         trial_unit=trial_unit if buzhoushan else None,
                                         expected_equipment=restored_equipment, restored_skills=restored_skills,
                                         restored_shortcuts=expected_shortcuts,
                                         trial_completed=bool(trial_atbs))
            restored = wait_for_status(status, gateway, lambda data: data["gateway_snapshot"]["world"]["members"], 6)
            member, = restored["gateway_snapshot"]["world"]["members"]
            check(gateway.pid != first_pid and restored["scene_id"] == scene_id
                  and member["character_id"] == identity["only_id"], "the restarted gateway did not restore the role")
            member_xyz = struct.unpack("<fff", struct.pack("<fff", *member["xyz"]))
            check(member_xyz == saved_xyz and loaded_xyz == saved_xyz,
                  f"restart position differed: saved {saved_xyz}, member {member_xyz}, load-data {loaded_xyz}")
            rust_location = None
            if rust_position_worker is not None:
                rust_location = restored["gateway_snapshot"]["sessions"][0]["rust_position"]
                check(rust_location["generation"] == 2 and rust_location["revision"] >= 1
                      and tuple(rust_location["xyz"]) == saved_xyz,
                      "restarted gateway did not restore the Rust location")
            restart_pid = gateway.pid
            if expected_equipment is not None:
                replay_avatar_toggle(client, copied_save, member["object_auto_id"], enabled=True,
                                     model=expected_equipment[0])
                before_atbs = restored["gateway_snapshot"]["sessions"][0]["equipment_flat_atbs"]
                check(before_atbs.get("14") == 0 and before_atbs.get("15") == 1,
                      "restored equipment contributions disagree with the occupied slots")
                expected_items = replay_staff_move(client, copied_save, member["object_auto_id"], expected_items,
                                                   equipping=True)
                after_atbs = wait_for_status(status, gateway, lambda s: s["gateway_snapshot"]["sessions"][0]
                                             ["equipment_flat_atbs"].get("14") == 6, 6)
                staff_check = {"template": 8913, "restored_bag_position": 203, "reequipped_position": 1810,
                               "flat_atbs_after_restart": before_atbs,
                               "flat_atbs_after_reequip": after_atbs["gateway_snapshot"]["sessions"][0]["equipment_flat_atbs"]}
                checkpoint = copied_save.read_bytes()
                next_tier = struct.pack("<BBHHHB", 0x29, 0x0B, 205, 0, 0, 0)
                check(client.request(next_tier, route=wire.ROUTE_CURRENT_GZS) == [bytes.fromhex("70cc0bcd00ff")]
                      and copied_save.read_bytes() == checkpoint, "a low-level role used the level-three gift")
            if buzhoushan:
                client.request(direct_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                client.request(trial_quest_request, 0, route=wire.ROUTE_CURRENT_GZS)
                if trial_atbs:
                    client.request(bytes.fromhex("290661090000000000"), 0, route=wire.ROUTE_CURRENT_GZS)
                leave, = client.request(wire.encode_world_return_to_selection(12), route=wire.ROUTE_CURRENT_GZS)
                check(wire.decode_gms_endgame_reply(leave)["success"], "early tutorial leave failed")
                client.check_no_tutorial_after_leave()
                restarted_save = copied_save.read_bytes()
                check(read_player_attributes(restarted_save)[75] == initial_balance + 100
                      and read_player_quest_units(restarted_save).get(2401) == trial_unit
                      and all(read_player_attributes(restarted_save)[key] == value for key, value in trial_atbs.items()),
                      "a repeated request changed the balance or active record after restart")
        check(source_save.read_bytes() == source, "the input save was changed during replay")
        scope = "buzhoushan" if buzhoushan else "xiaosangcun"
        return {"passed": True, "scope": f"original_client_protocol_on_isolated_{scope}",
                "release": package, "scene_id": scene_id, "before": before, "after": after,
                "fresh_creation": {"input_scene_id": scene_id, "marker": "playerbegin",
                                   "started_with_empty_slot": True, "level_before_entry": 0}
                if create_fresh else None,
                "entry_fallback": {"input_scene_id": 80, "marker": "playerbegin", "load_data_xyz": initial_load_xyz}
                if buzhoushan and not create_fresh else None,
                "synced_player_attributes": expected_attributes,
                "synced_item_count": len(expected_items),
                "first_entry_grants": len(starter_reference["grants"]) if starter_reference else 0,
                "first_entry_shortcuts": starter_reference["initial_shortcuts"] if starter_reference else [],
                "restored_bag_moves": bag_moves,
                "verified_equipment_appearance": expected_equipment,
                "restored_equipment_appearance": restored_equipment,
                "staff_move": staff_check,
                "gift_grants_restored_on_restart": gift_grants,
                "initial_npc_templates": npc_templates, "initial_npc_count": initial_npc_count,
                "welcome_quest": {"quest_id": 2400, "status": 1, "bound_money_reward": 100,
                                  "duplicate_request_rewarded": False} if buzhoushan else None,
                "trial_quest": ({"quest_id": 2401, "status": 1, "experience": trial_atbs[41], "restored_on_restart": True}
                                if trial_atbs else {"quest_id": 2401, "status": 2, "local_only_id": trial_unit[3],
                                                   "progress": list(trial_unit[4:]), "restored_on_restart": True})
                if buzhoushan else None,
                "combat_before_trial": bool(trial_atbs),
                "tutorial": {"movie": 1113, "welcome": 5100, "persisted_step": trial_step,
                             "cancelled_on_early_leave": True} if buzhoushan else None,
                "commands": snapshot["lobby_counts"], "source_save_unchanged": True,
                "rust_position_restored_over_stale_v11": rust_location,
                "restart": {"previous_pid": first_pid, "new_pid": restart_pid, "member": member,
                            "load_data_xyz": loaded_xyz}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("source_save", type=Path)
    parser.add_argument("--buzhoushan", action="store_true", help="verify native NPCs and mesh movement in scene 133")
    parser.add_argument("--starter-reference", type=Path, help="replay a level-zero role against a captured starter inventory")
    parser.add_argument("--check-trial-combat", action="store_true", help="verify crystal combat, loot and quest completion")
    parser.add_argument("--create-fresh", action="store_true", help="create the trial role in an empty save directory")
    parser.add_argument("--rust-position-worker", type=Path, help="verify scene 133 using a compiled Rust world-worker")
    args = parser.parse_args()
    if args.check_trial_combat and not (args.buzhoushan and args.starter_reference):
        parser.error("--check-trial-combat requires --buzhoushan and --starter-reference")
    if args.create_fresh and not (args.buzhoushan and args.starter_reference):
        parser.error("--create-fresh requires --buzhoushan and --starter-reference")
    if args.rust_position_worker is not None and not args.buzhoushan:
        parser.error("--rust-position-worker requires --buzhoushan")
    reference = (json.loads(args.starter_reference.read_text(encoding="utf-8-sig"))
                 if args.starter_reference else {})
    print(json.dumps(verify(args.archive, args.source_save, buzhoushan=args.buzhoushan,
                            starter_reference=reference.get("starter_inventory"),
                            expected_equipment=reference.get("own_create_equipment"),
                            check_trial_combat=args.check_trial_combat, create_fresh=args.create_fresh,
                            rust_position_worker=args.rust_position_worker),
                     ensure_ascii=False, indent=2))
