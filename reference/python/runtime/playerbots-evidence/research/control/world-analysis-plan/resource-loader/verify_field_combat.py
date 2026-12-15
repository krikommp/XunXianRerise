"""Run Fox Slope combat against an isolated scene 80 and temporary Rust journal."""

import argparse
import json
import math
from pathlib import Path
import struct
import tempfile
from unittest.mock import patch

from configured_world import open_configured_world
from world_snapshot import WorldSnapshot
from field_combat import FIELD_TABLES, MONEY
from field_practice import SPAWN, practice_role
from gateway_scene import GatewayScene
from item_use_runtime import ITEM_USE_TABLES
from native_gateway_server import GatewayPeerSession, NativeGatewayServer, TrialImpact, nt
from player_save_codec import (
    append_player_quest_unit, decode_player_save, encode_player_save, read_player_attributes, read_player_items,
    read_player_quest_units, seed_player_inventory, update_player_attributes, update_player_quest_status,
)
from preload_refresh import configured_host_type
from rust_position_worker import RustPositionWorker
from scene_areas import SCENE_TABLE
from scene_construction import construct_scene
from scene_refresh_objects import NPC_COMBAT_ATTRIBUTES_TABLE
from starter_inventory import STARTER_TABLES, initialize_starter_inventory
from trial_combat import STEP_SECONDS, TRIAL_COMBAT_TABLES, TrialCombat
from area_query import REFRESH_TEMPLATE_TABLES


def check(value, detail):
    if not value:
        raise AssertionError(detail)


def field_setup(archive):
    mount, config = open_configured_world(archive, ("mb", "dynamicmb", "script", "scn"), service="world")
    with mount as resources:
        ids = (SCENE_TABLE, 22, 102, 121, 149, 503, 504, *REFRESH_TEMPLATE_TABLES, NPC_COMBAT_ATTRIBUTES_TABLE,
               *STARTER_TABLES, *ITEM_USE_TABLES, *TRIAL_COMBAT_TABLES, *FIELD_TABLES)
        snapshot = WorldSnapshot.load(resources, scene_ids=[], components=("height",), main_ids=ids, dynamic_ids=(),
                                      character_encoding=config["character_encoding"])
        host = configured_host_type(config)
        definition = snapshot.scene_definition(80, host)
        _, scene = snapshot.read_scene_resource_set(resources, definition)
        receipt, objects = construct_scene(snapshot.data, scene, definition, 1, 0)
    return snapshot.data.main, scene, receipt, objects, host["server_index"]


def make_world(setup, worker):
    tables, scene, receipt, objects, line = setup
    combat = TrialCombat(tables.manager, objects.objects)
    combat.critical_draw = lambda limit: limit - 1
    combat.resistance_draw = lambda limit: limit - 1
    combat.ground_cast = worker.ground_cast
    combat.physical_noncritical = worker.physical_noncritical
    combat.spell_noncritical = worker.spell_noncritical
    combat.cast_method_jump = worker.cast_method_jump
    return GatewayScene(scene, receipt, objects, line, trial_combat=combat)


def initial_save(tables, career=6):
    fresh = update_player_attributes(encode_player_save(), {0: 57, 42: career, 1: 0})
    save, _ = initialize_starter_inventory(tables, fresh, 1)
    return save


def sentry_id(world, template=25124):
    target, = [i for i, obj in world.refresh_objects.items() if obj["template_id"] == template]
    return target


def verify_pools(setup, worker):
    world = make_world(setup, worker)
    combat = world.trial_combat
    check(len(combat.crystals) == 3, "unexpected attackable scene 80 set")
    for template, level, hp, defense in ((25123, 4, 64, 28), (25124, 3, 61, 18), (25133, 5, 75, 40)):
        target = sentry_id(world, template)
        npc = combat.crystals[target]
        enemy = npc.sentry
        check((enemy.level, npc.health, npc.physical_defense, npc.respawn_seconds) == (level, hp, defense, 20),
              ("sentry profile", template))
        check([enemy.choose(i).skill for i in (0, 69, 70, 99)] == [6010, 6010, 6011, 6011], "attack weights")
        for roll, expected in ((10000, ((15607, 1),)), (10001, ())):
            draws = iter([roll, 999999, 999999, 999999])

            def draw(bound):
                return next(draws) if bound == 1_000_000 else 0

            check(combat.drop_tables.roll(enemy, draw) == expected, ("drop boundary", template, roll))
        check(combat.drop_tables.roll(enemy, lambda n: n - 1) == ((MONEY, 1),), "money roll")
    target = sentry_id(world)
    npc = combat.crystals[target]
    for career in range(1, 11):
        profile = initial_save(setup[0], career)
        for choice, expected in zip(npc.sentry.choices, (7, 12)):
            changed, _, damage, hp, _ = npc.sentry.strike(combat, choice.action, profile, None, 0, 105)
            check((damage, hp) == (expected, read_player_attributes(profile)[7] - expected)
                  and read_player_attributes(changed).get(9, 0) == (expected if career <= 2 else 0),
                  (career, choice.action.skill, "incoming damage"))
    save = update_player_quest_status(append_player_quest_unit(initial_save(setup[0]), 2401, 1, 0), 2401, 2)
    npc.health = 1
    with patch.object(combat.drop_tables, "roll", return_value=((15607, 1), (MONEY, 1))) as rolls:
        first = combat.hit(save, target, 4001, luck=105)
        check(first == combat.hit(save, target, 4001, luck=105) and rolls.call_count == 1, "re-rolled fatal hit")
    updated, health, _, own, eligible = first
    check(eligible and not health and updated == save and [p[4] for p in own] == [0, 1], "private item slots")
    npc.die(100, 1)
    full = seed_player_inventory(update_player_attributes(encode_player_save(), {0: 57, 7: 1}), (), {1: 0})
    check(combat.collect(full, 1, npc.position, target, 1, monotonic=101) is None, "full bag")
    check(combat.collect(save, 2, npc.position, target, 1, monotonic=101) is None, "non-owner pickup")
    granted, _ = combat.collect(save, 1, npc.position, target, 1, monotonic=101)
    check(read_player_attributes(granted)[35] == 1 and read_player_quest_units(granted) == read_player_quest_units(save)
          and [(i["box"], i["quantity"]) for i in read_player_items(granted).values()
               if i["template_id"] == 15607] == [(1, 1)], "field reward or trial quest leaked")


def encounter(setup, worker, role, distance=0.5, career=6, *, spawn=None, level=1):
    world = make_world(setup, worker)
    target = sentry_id(world)
    npc = world.trial_combat.crystals[target]
    x, y, z = npc.position
    actor = GatewayPeerSession(("127.0.0.1", 1), 1, role, "pilot", role, role, "pilot", b"", 80, world.gzs_index)
    actor.in_world = actor.original_client = True
    actor.appearance = (57, level, career)
    actor.senders = {0: nt.SafeSender(1)}
    actor.saved_entry_blob = initial_save(setup[0], career)
    if level != 1:
        actor.saved_entry_blob = update_player_attributes(actor.saved_entry_blob, {1: level})
    origin, _ = world.straight_ground_move(actor, npc.position, spawn or (x - distance, y, z))
    actor.rust_position = worker.enter(role, role, worker.candidate(role, role, origin))
    actor.position_xyz = actor.rust_position.xyz
    world.update_member(actor, actor.position_xyz)
    server = NativeGatewayServer(world_scene=world, preview_world_entry=True, preview_sight_radius=16)
    # Isolate one skill's packets. Chained attacks have their own multi-career replay.
    server._followup_basic = lambda *args: None
    server.online_by_char_name["pilot"] = actor
    server.position_worker = worker
    packets = []
    server._queue_world_preview = lambda peer, body: packets.append(body)
    server.control_plane.write_v11_save = lambda ident, data: None
    server._refresh_preview_sight()
    check(actor.preview_visible.get(target) == "npc", "sentry not visible")
    packets.clear()
    return server, actor, target, npc, packets


def request(server, actor, skill, target):
    nav = server.world_scene.preview_navigation_id(actor.position_xyz)
    server._dispatch_world(actor, struct.pack("<BBHH22xfffQI", 0x4A, 2, skill, target, *actor.position_xyz, nav, 17))


def verify_sentry_push(setup, worker):
    from native_gateway_server import SentryFight
    server, actor, target, npc, packets = encounter(setup, worker, 80, level=81)
    combat = server.world_scene.trial_combat
    origin = tuple(actor.position_xyz)
    try:
        slam = combat.definitions.area(196, 6112, combat.metres_per_yard)
        with patch("native_gateway_server.time.monotonic") as clock:
            clock.return_value = 100
            fight = SentryFight(attack=slam, swing_at=100)
            actor.timed_buffs[7517] = (1, 101)
            before = read_player_attributes(actor.saved_entry_blob)[7]
            check(server._apply_sentry_hit(combat, npc.sentry, fight, actor, npc), "resisted slam")
            check(read_player_attributes(actor.saved_entry_blob)[7] < before and not actor.posture
                  and not actor.manual_motion, "posture immunity must preserve damage")
            actor.timed_buffs.clear()
            fight.swing_at = clock.return_value = 102
            server._set_guard(actor, 101)
            check(server._apply_sentry_hit(combat, npc.sentry, fight, actor, npc)
                  and not actor.posture, "guarded slam displaced player")
            server._set_guard(actor, None)
            packets.clear()
            check(server._apply_sentry_hit(combat, npc.sentry, fight, actor, npc), "slam push")
            check(actor.manual_motion is not None and actor.posture.first == 2, "missing push")
            endpoint = actor.manual_motion.destination
            check(abs(endpoint[0] - origin[0] + .5) < .005 and abs(endpoint[2] - origin[2]) < .01,
                  ("push direction", origin, npc.position, endpoint))
            check([p[4] for p in packets if p[1] in (0x8e, 0x81)] == [3, 8], "push status and motion")
            request(server, actor, 15, 0)
            check(actor.guard_since is None and actor.pending_trial_cast is None, "guard during push")
            clock.return_value = 103
            server._poll_trial_casts()
            check(not actor.posture and actor.manual_motion is None and
                  abs(actor.position_xyz[0] - endpoint[0]) < .005 and
                  [p[4] for p in packets if p[1] == 0x8e] == [3, 0], "push recovery")
    finally:
        server.stop()


def verify_sentry_control(setup, worker):
    from dataclasses import replace
    from field_combat import CounterAttack, melee_action
    from native_gateway_server import SentryFight
    for role, table, key in ((122, 196, 7342), (123, 220, 13740)):
        server, actor, target, npc, packets = encounter(setup, worker, role, distance=-3, level=81)
        combat = server.world_scene.trial_combat
        try:
            action = melee_action(combat.definitions, table, key, combat.metres_per_yard)
            npc.sentry = replace(npc.sentry, choices=(CounterAttack(100, action),), interval=(200, 200))
            victim = actor.character_id, actor.client_id
            fight = SentryFight(targets={victim: 1})
            combat.sentry_fights[target] = fight
            hp = read_player_attributes(actor.saved_entry_blob)[7]
            origin = tuple(actor.position_xyz)
            with patch("native_gateway_server.time.monotonic") as clock:
                for tick in range(86):
                    clock.return_value = 100 + tick * STEP_SECONDS + (1e-8 if tick else 0)
                    server._poll_trial_casts()
                    if tick == 31:
                        check(tuple(actor.position_xyz) == origin and 18270 not in actor.timed_buffs, "early transfer")
                    if tick == 32:
                        check(18270 in actor.timed_buffs and abs(actor.timed_buffs[18270][1] - 103.28) < 1e-6,
                              ("field stun", key, actor.timed_buffs))
                        check(tuple(actor.position_xyz) == tuple(actor.rust_position.xyz)
                              and math.dist(actor.position_xyz[::2], npc.position[::2]) < .02,
                              ("transfer position", key, actor.position_xyz, npc.position))
                    if tick == 81:
                        request(server, actor, 15, 0)
                        check(not actor.pending_trial_cast and actor.guard_since is None, "cast while stunned")
                check(not fight.sequence and 18270 not in actor.timed_buffs, "control expired")
                request(server, actor, 15, 0)
                check(actor.pending_trial_cast is not None or actor.guard_since is not None, "guard after stun")
            ident = server.world_scene.player_auto_ids[actor.character_id]
            states = [p[4] for p in packets if p[:4] == struct.pack("<BBH", 0x71, 0x8F, ident)
                      and struct.unpack_from("<H", p, 5)[0] == 18270]
            moves = [p for p in packets if p[:5] == struct.pack("<BBHB", 0x71, 0x81, ident, 6)]
            check(states == [0, 1] and len(moves) == 1 and not any(p[1] == 0x91 for p in packets)
                  and read_player_attributes(actor.saved_entry_blob)[7] == hp, ("control packets", key, states, moves))
        finally:
            server.stop()


def verify_boss_branch(setup, worker):
    from dataclasses import replace
    from field_combat import CounterAttack, melee_action
    from native_gateway_server import SentryFight
    for role, key, protected in ((124, 14065, False), (125, 14160, True)):
        server, actor, target, npc, packets = encounter(setup, worker, role, distance=-.5, career=3, level=81)
        combat = server.world_scene.trial_combat
        try:
            # Keep the level-81 field role alive for the follow-up and recovery.
            attrs = read_player_attributes(actor.saved_entry_blob)
            hp = attrs[7] + 5000
            actor.saved_entry_blob = update_player_attributes(actor.saved_entry_blob, {4: attrs[4] + 500, 7: hp})
            action = melee_action(combat.definitions, 220, key, combat.metres_per_yard)
            npc.sentry = replace(npc.sentry, choices=(CounterAttack(100, action),), interval=(200, 200))
            fight = SentryFight(targets={(actor.character_id, actor.client_id): 1})
            combat.sentry_fights[target] = fight
            if protected:
                server._set_timed_buff(actor, 7517, 108)
            origin = npc.position
            hits = []
            with patch("native_gateway_server.time.monotonic") as clock:
                for tick in range(110):
                    clock.return_value = 100 + tick * STEP_SECONDS + (1e-8 if tick else 0)
                    index = len(packets)
                    server._poll_trial_casts()
                    hits.extend((tick, struct.unpack_from("<I", p, 4)[0]) for p in packets[index:]
                                if p[1] == 0x91 and p[8] in (3, 4))
                    if tick == 28 and not protected:
                        check(actor.posture.kind == 4 and abs(actor.posture.until - (100 + 43 * STEP_SECONDS)) < 1e-6
                              and abs(actor.manual_motion.speed - .16) < 1e-6, "push speed and deadline")
                    if tick == 52:
                        check(bool(fight.travel) != protected and (actor.posture is None if protected
                              else actor.posture is not None and actor.posture.kind == 1),
                              ("end jump", key, actor.posture, fight.travel))
            check([t for t, _ in hits] == ([28] if protected else [28, 73])
                  and hp - read_player_attributes(actor.saved_entry_blob)[7] == sum(n for _, n in hits),
                  ("boss branch strikes", key, hits, actor.posture))
            check(sum(p[1] == 0x88 for p in packets) == 1 and not fight.sequence
                  and not actor.posture and not actor.manual_motion
                  and (npc.position == origin) == protected, ("boss branch recovery", key))
        finally:
            server.stop()


def verify_sentry_combo(setup, worker):
    from dataclasses import replace
    from field_combat import melee_choices
    from native_gateway_server import SentryFight
    server, actor, target, npc, packets = encounter(setup, worker, 121, level=81)
    combat = server.world_scene.trial_combat
    try:
        pool = melee_choices(combat.definitions, 691, combat.metres_per_yard, table=217)
        npc.sentry = replace(npc.sentry, choices=pool, interval=(100, 100))
        check([npc.sentry.choose(i).skill for i in (0, 69, 70, 99)] == [10778, 10778, 10779, 10779],
              "multi-method selection")
        fight = SentryFight(targets={(actor.character_id, actor.client_id): 1})
        combat.sentry_fights[target] = fight
        hp = read_player_attributes(actor.saved_entry_blob)[7]
        origin = actor.position_xyz
        hits = []
        with patch("native_gateway_server.time.monotonic") as clock, patch(
                "native_gateway_server.secrets.randbelow", side_effect=lambda n: 70 if n == 100 else 0):
            for tick in range(100):
                clock.return_value = 100 + tick * STEP_SECONDS
                index = len(packets)
                server._poll_trial_casts()
                hits.extend((tick, struct.unpack_from("<I", p, 4)[0]) for p in packets[index:] if p[1] == 0x91)
        starts = [struct.unpack_from("<HHHB", p, 2) for p in packets if p[1] == 0x88]
        check(starts == [(target, 10779, server.world_scene.player_auto_ids[actor.character_id], 0)]
              and [t for t, _ in hits] == [25, 35, 46], ("field combo", starts, hits))
        check(not fight.sequence and actor.position_xyz == origin and all(n > 0 for _, n in hits)
              and hp - read_player_attributes(actor.saved_entry_blob)[7] == sum(n for _, n in hits),
              ("field combo hp", hp, hits))
    finally:
        server.stop()


def verify_charge_recovery(setup, worker):
    from dataclasses import replace
    from field_combat import melee_choices
    from native_gateway_server import SentryFight
    server, actor, target, npc, packets = encounter(setup, worker, 120, distance=-3, level=81)
    combat = server.world_scene.trial_combat
    try:
        pool = melee_choices(combat.definitions, 22, combat.metres_per_yard)
        npc.sentry = replace(npc.sentry, choices=pool, interval=(250, 250))
        fight = SentryFight(targets={(actor.character_id, actor.client_id): 1})
        combat.sentry_fights[target] = fight
        start = tuple(actor.position_xyz)
        hp = read_player_attributes(actor.saved_entry_blob)[7]
        with patch("native_gateway_server.time.monotonic") as clock, patch(
                "native_gateway_server.secrets.randbelow", side_effect=lambda n: 90 if n == 100 else 0):
            for tick in range(201):
                clock.return_value = 100 + tick * STEP_SECONDS
                server._poll_trial_casts()
                if actor.posture and actor.posture.kind in (1, 2):
                    request(server, actor, 15, 0)
                    check(actor.guard_since is None and actor.pending_trial_cast is None, "guard while down")
            ident = server.world_scene.player_auto_ids[actor.character_id]
            stages = [struct.unpack_from("<Bii", p, 4) for p in packets
                      if p[:4] == struct.pack("<BBH", 0x71, 0x8E, ident)]
            check(stages == [(4, 6, 100), (1, 100, 0), (2, 30, 0), (0, 0, 0)],
                  ("charge recovery", stages))
            check(not actor.posture and not actor.manual_motion and
                  abs(actor.position_xyz[0] - start[0] - 1.5) < .015, ("charge displacement", start, actor.position_xyz))
            hits = [p for p in packets if p[:4] == struct.pack("<BBH", 0x71, 0x91, ident)]
            check(len(hits) == 1 and read_player_attributes(actor.saved_entry_blob)[7] < hp,
                  "multiple charge strikes")
            request(server, actor, 15, 0)
            server._poll_trial_casts()
            check(actor.pending_trial_cast and actor.pending_trial_cast.skill_id == 15, "guard request after standing")
            for _ in range(12):
                clock.return_value += STEP_SECONDS
                server._poll_trial_casts()
            check(actor.guard_since is not None, "guard unavailable after standing")
    finally:
        server.stop()


def verify_retaliation(setup, worker):
    scenarios = (("normal", 1), ("heavy", 1), ("guard", 1), ("escape", 1), ("lethal", 1),
                 ("rage", 1), ("rage", 3), ("guard", 81))
    for role, (scenario, level) in enumerate(scenarios, 10):
        server, actor, target, npc, packets = encounter(
            setup, worker, role, career=1 if scenario == "rage" else 6, level=level)
        world = server.world_scene
        combat = world.trial_combat
        if scenario == "lethal":
            actor.saved_entry_blob = update_player_attributes(actor.saved_entry_blob, {7: 1})
        before = read_player_attributes(actor.saved_entry_blob)
        try:
            with patch("native_gateway_server.time.monotonic") as clock, patch(
                    "native_gateway_server.secrets.randbelow",
                    side_effect=lambda n: (90 if scenario == "heavy" else 0) if n == 100 else 5 % n):
                clock.return_value = 100
                actor.trial_impacts.append(TrialImpact(100, target, 2001, 0, 105, 50) if scenario == "rage"
                                           else TrialImpact(100, target, 4007, 0, 105))
                server._poll_trial_casts()
                attack = 6011 if scenario == "heavy" else 6010
                hit = 9 if scenario == "heavy" else 11
                check(any(b[:8] == struct.pack("<BBHHH", 0x71, 0x88, target, attack, world.player_auto_ids[role])
                          for b in packets), (scenario, "no counterattack"))
                for tick in range(1, hit + 2):
                    clock.return_value = 100 + tick * (STEP_SECONDS + 1e-8)
                    if scenario == "guard" and tick == 6:
                        request(server, actor, 15, 0)
                    if scenario == "escape" and tick == 3:
                        x, y, z = actor.position_xyz
                        destination, _ = world.straight_ground_move(actor, actor.position_xyz, (x + 3.5, y, z))
                        actor.rust_position = worker.move(role, actor.rust_position, destination)
                        actor.position_xyz = actor.rust_position.xyz
                        world.update_member(actor, actor.position_xyz)
                    server._poll_trial_casts()
                    damaged = tick >= hit and scenario not in ("escape", "guard")
                    loss = (12 if scenario == "heavy" else 7) if damaged else 0
                    attrs = read_player_attributes(actor.saved_entry_blob)
                    check(attrs[7] == max(0, before[7] - loss), (scenario, tick, attrs[7]))
                    if scenario == "guard":
                        cost = 5 if level == 1 else 3
                        check(attrs[10] == before[10] - (cost if tick >= hit else 0), ("guard", level, tick, attrs[10]))
                    if scenario == "rage":
                        divisor = 2 if level == 1 else 3
                        check(attrs.get(9, 0) == 3 // divisor + 2 * loss // divisor,
                              ("received rage", level, tick, attrs.get(9, 0)))
                if scenario == "lethal":
                    check(not combat.sentry_fights and not worker.settle_fight(role, actor.rust_position),
                          "dead victim retained threat")
                    origin = actor.position_xyz
                    with patch.object(world, "move_position", return_value=npc.position) as move:
                        server._dispatch_world(actor, nt.encode_world_move(*npc.position, npc.navigation))
                        move.assert_not_called()
                    request(server, actor, 4007, target)
                    check(actor.position_xyz == origin and not actor.pending_trial_cast
                          and not actor.manual_motion and not actor.trial_approach, "dead victim resumed actions")
        finally:
            server.stop()


def verify_revival(setup, worker, level=1):
    from verify_career_combat import BASICS

    command = bytes.fromhex("291b00000000000000")
    for career in range(1, 11):
        role = 80 + career if level == 1 else 100 + career
        server, actor, target, npc, packets = encounter(setup, worker, role, career=career, level=level)
        try:
            world = server.world_scene
            combat = world.trial_combat
            before = read_player_attributes(actor.saved_entry_blob)
            original = actor.rust_position.xyz
            server._dispatch_world(actor, command)
            check(not packets and actor.rust_position.xyz == original, "living player used return")
            actor.saved_entry_blob = update_player_attributes(actor.saved_entry_blob, {7: 1})
            if career == 3:
                server._gain_sword(actor)
                server._poll_sword_states()
            with patch("native_gateway_server.time.monotonic", return_value=100) as clock, patch(
                    "native_gateway_server.secrets.randbelow", return_value=5):
                request(server, actor, BASICS[career - 1], target)
                for tick in range(120):
                    clock.return_value = 100 + tick * (STEP_SECONDS + 1e-8)
                    server._poll_trial_casts()
                    server._poll_sword_states()
                    if actor.revive_at is not None:
                        break
                fallen_at = clock.return_value
                clock.return_value += STEP_SECONDS
                server._poll_trial_casts()
            dead = actor.saved_entry_blob
            player = world.player_auto_ids[role]
            check(decode_player_save(dead)["safe_fields"]["dead_area_id"] == 2
                  and read_player_attributes(dead)[7] == 0 and read_player_attributes(dead)[34] == 1
                  and struct.pack("<BBHB", 0x71, 0x80, player, 1) in packets
                  and not actor.visible_sword_states and not combat.sentry_fights, (career, "death state"))
            packets.clear()
            for invalid in (command[:4], command + b"\0", b"\x29\x1b\x01" + command[3:]):
                server._dispatch_world(actor, invalid)
            with patch.object(server.control_plane, "write_v11_save", side_effect=OSError("save failed")):
                server._dispatch_world(actor, command)
            check(actor.saved_entry_blob == dead and actor.rust_position.xyz == original
                  and not packets, "failed revival moved or healed player")
            check(actor.revive_at == fallen_at + 1801, "ordinary return delay")
            if career == 1:
                with patch("native_gateway_server.time.monotonic", return_value=actor.revive_at - .01) as clock:
                    server._poll_trial_casts()
                    check(actor.saved_entry_blob == dead, "auto-return fired early")
                    packets.clear()
                    clock.return_value = actor.revive_at
                    server._poll_trial_casts()
            else:
                server._dispatch_world(actor, command)
            check(actor.revive_at is None, "return event was not cancelled")
            saved = actor.saved_entry_blob
            attrs = read_player_attributes(saved)
            fields = decode_player_save(saved)["safe_fields"]
            x, y, z = actor.position_xyz
            check(fields["dead_area_id"] == 0 and attrs[34] == 1 and attrs[1] == level and abs(x - 2411.43) < .001
                  and abs(z - 1292.02) < .001 and actor.rust_position.xyz == world.members[role][1]
                  and actor.rust_position.xyz == tuple(fields["last_pos_" + k] for k in "xyz"),
                  (career, "revival landing"))
            check(all(attrs.get(i, 0) == before.get(i, 0) // 5 for i in (7, 8, 10))
                  and attrs.get(25) == before.get(25) and read_player_items(saved) == read_player_items(dead),
                  (career, "revival vitals", attrs))
            check(packets[0][:5] == struct.pack("<BBHB", 0x71, 0x81, player, 6)
                  and packets[1] == struct.pack("<BBHB14x", 0x71, 0x85, player, 13), "revival wire order")
            packets.clear()
            server._dispatch_world(actor, command)
            check(not packets and actor.saved_entry_blob == saved, "duplicate revival")
            request(server, actor, 15, 0)
            check(actor.pending_trial_cast and actor.pending_trial_cast.skill_id == 15,
                  (career, "could not guard after revival"))
        finally:
            server.stop()


def verify_field_loop(setup, worker):
    server, actor, target, npc, packets = encounter(setup, worker, 30, distance=-3.0)
    world = server.world_scene
    combat = world.trial_combat
    initial_position = npc.position
    try:
        with patch("native_gateway_server.time.monotonic") as clock, patch(
                "native_gateway_server.secrets.randbelow", return_value=5), patch(
                "trial_combat.secrets.randbits", return_value=1), patch.object(
                combat.drop_tables, "roll", return_value=((15607, 1), (MONEY, 1))) as rolls:
            clock.return_value = 100
            for tick in range(500):
                clock.return_value = 100 + tick * (STEP_SECONDS + 1e-8)
                if not actor.pending_trial_cast and not actor.trial_cooldowns:
                    request(server, actor, 4001, target)
                server._poll_trial_casts()
                if not npc.health:
                    break
            attrs = read_player_attributes(actor.saved_entry_blob)
            check(npc.owner == 30 and not npc.health and rolls.call_count == 1 and 0 < attrs[7] < 100,
                  ("field kill", attrs, npc))
            check(npc.position != initial_position and not combat.sentry_fights
                  and not worker.settle_fight(30, actor.rust_position), "chase or combat exit")
            check([p[4] for p in packets if p[:4] == struct.pack("<BBH", 0x71, 0x81, target)] == [1, 8],
                  "sentry movement packets")
            check(tuple(world._refresh.objects[target]["position_xz"]) == initial_position[::2], "moved spawn marker")
            killed = clock.return_value
            server._dispatch_world(actor, struct.pack("<BBH24x", 0x4A, 7, target))
            for _ in range(2):
                server._dispatch_world(actor, bytes.fromhex("290e00000000000000"))
            check(npc.looted and read_player_attributes(actor.saved_entry_blob)[35] == 1
                  and sum(i["quantity"] for i in read_player_items(actor.saved_entry_blob).values()
                          if i["template_id"] == 15607) == 1, "single sentry pickup")
            successor = world.next_player_auto_id
            for delta in (5, 19.99, 20):
                clock.return_value = killed + delta
                server._poll_trial_casts()
                check(target not in combat.crystals and (successor in combat.crystals) == (delta == 20), "respawn time")
            replacement = combat.crystals[successor]
            check(replacement.health == 61 and replacement.sentry == npc.sentry and replacement.rolled_drops is None
                  and replacement.generation == 1 and replacement.object_id == successor
                  and replacement.owner is None, "sentry resurrection")
    finally:
        server.stop()


def verify_practice_duels(setup, worker):
    from verify_career_combat import BASICS

    for case, career in enumerate((*range(1, 11), 3), 1):
        basic = BASICS[career - 1]
        server, actor, target, npc, packets = encounter(setup, worker, 60 + case, career=career, spawn=SPAWN)
        try:
            actor.saved_entry_blob, profile = practice_role(setup[0], career)
            x, _, z = actor.position_xyz
            check(abs(x - SPAWN[0]) < .01 and abs(z - SPAWN[2]) < .01, "practice spawn drift")
            combat = server.world_scene.trial_combat
            if case == 11:
                combat.cast_method_jump = lambda seed, chance: True
            with patch("native_gateway_server.time.monotonic") as clock, patch(
                    "native_gateway_server.secrets.randbelow", return_value=5), patch(
                    "trial_combat.secrets.randbits", return_value=1), patch.object(
                    combat.drop_tables, "roll", return_value=()):
                clock.return_value = 100
                request(server, actor, basic, target)
                for tick in range(500):
                    clock.return_value = 100 + tick * (STEP_SECONDS + 1e-8)
                    server._poll_trial_casts()
                    if not npc.health:
                        break
                check(not npc.health and not npc.owner and not combat.sentry_fights
                      and 0 < read_player_attributes(actor.saved_entry_blob)[7] < profile["hp"]
                      and not any(p[:2] == b"\x71\x8d" for p in packets), (career, "practice duel"))
                if case == 11:
                    check(combat.crystals[sentry_id(server.world_scene, 25123)].health == 64,
                          "practice position pulled the adjacent sentry")
                clock.return_value += 5
                server._poll_trial_casts()
                check(target not in combat.crystals, (career, "empty corpse not removed"))
        finally:
            server.stop()


def verify_sword_area(setup, worker):
    # From the east, the lucky finisher should still engage both sentries.
    server, actor, target, npc, packets = encounter(setup, worker, 72, distance=-3, career=3)
    try:
        world = server.world_scene
        combat = world.trial_combat
        adjacent = sentry_id(world, 25123)
        combat.cast_method_jump = lambda seed, chance: True
        with patch("native_gateway_server.time.monotonic") as clock, patch(
                "native_gateway_server.secrets.randbelow", return_value=5):
            clock.return_value = 100
            request(server, actor, 3001, target)
            for tick in range(120):
                clock.return_value = 100 + tick * (STEP_SECONDS + 1e-8)
                server._poll_trial_casts()
                if adjacent in combat.sentry_fights:
                    break
            check(set(combat.sentry_fights) == {target, adjacent} and 0 < npc.health < 61
                  and 0 < combat.crystals[adjacent].health < 64, "lucky finisher missed second sentry")
            enemies = (target, adjacent)
            launched = clock.return_value
            server._interrupt_trial_cast(actor, basic_only=True)
            packets.clear()
            for enemy in enemies:
                check(abs(combat.crystals[enemy].airborne_until - launched - 18 * STEP_SECONDS) < 1e-6 and
                      combat.sentry_fights[enemy].swing_at is None, (enemy, "lucky launch"))
            for offset in range(1, 100):
                clock.return_value = launched + offset * (STEP_SECONDS + 1e-8)
                server._poll_trial_casts()
                if offset < 73:  # 18 airborne, 25 down, 30 getting up
                    check(not any(p[1] == 0x88 for p in packets), ("retaliation before standing", offset))
            for enemy in enemies:
                check(any(p[:6] == struct.pack("<BBHH", 0x71, 0x88, enemy, 6010) for p in packets),
                      (enemy, "missing independent retaliation after recovery"))
    finally:
        server.stop()


def verify(setup, worker):
    verify_pools(setup, worker)
    verify_retaliation(setup, worker)
    verify_sentry_push(setup, worker)
    verify_sentry_combo(setup, worker)
    verify_boss_branch(setup, worker)
    verify_sentry_control(setup, worker)
    verify_charge_recovery(setup, worker)
    verify_revival(setup, worker)
    verify_revival(setup, worker, level=81)
    verify_field_loop(setup, worker)
    verify_practice_duels(setup, worker)
    verify_sword_area(setup, worker)
    return {"sentry_templates": [25123, 25124, 25133], "field_drops": True, "retaliation_cases": 8,
            "pursuit_kill_loot_respawn": True, "practice_duels": 10, "sword_area_positions": 2,
            "player_revivals": 20, "charge_recovery": True, "combo_hits": 3, "control_transfers": 2, "boss_branches": 2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("worker", type=Path)
    args = parser.parse_args()
    setup = field_setup(args.archive)
    with tempfile.TemporaryDirectory() as work, RustPositionWorker(args.worker, Path(work) / "field.journal") as worker:
        print(json.dumps(verify(setup, worker)))


if __name__ == "__main__":
    main()
