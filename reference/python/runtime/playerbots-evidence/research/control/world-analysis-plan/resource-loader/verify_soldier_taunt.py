"""Offline player cast locks and soldier taunt saturation, retry and expiry."""
import argparse
import struct
from pathlib import Path
from unittest.mock import patch

import verify_career_combat as fixtures
from native_gateway_server import SentryFight, TrialImpact
from field_combat import CounterAttack, Sentry
from verify_resource_app import check


def player_casts(tables, combat, objects, *, reject=None):
    for key, group, seconds in ((2007, 53, 6), (2008, 53, 6), (2026, 53, 6), (2027, 11272, 3)):
        save, _ = fixtures.practice_role(tables, 2 if key < 2020 else 1, 133, training=True)
        server, actor = fixtures.private_scene(combat, fixtures.update_player_attribute(save, 9, 80), objects)
        try:
            npc = combat.crystals[42]
            contact = combat.definitions[196, 6010].contact(combat.metres_per_yard)
            npc.sentry = Sentry(90, 100, 10, .1, (CounterAttack(100, contact),), (9, 9), (), (0, 0, 0))
            owner = actor.character_id, actor.client_id
            fight = combat.sentry_fights[42] = SentryFight(targets={owner: 1}, victim=owner, ready=200)
            server._queue_world_preview = lambda *args: None
            if reject:
                from copy import deepcopy
                rival_peer = deepcopy(actor)
                rival_peer.character_id = rival_peer.client_id = 99
                rival_peer.character_name = 'rival'
                server.online_by_char_name['rival'] = rival_peer
                server.world_scene.player_auto_ids[99] = 74
                rival = (99, 99)
                fight.targets[rival] = 10
                fight.taunt, fight.taunt_group = rival, group
                npc.effects[group] = (1, 102.5)
                if reject == 'immune':
                    # 17570 -> 4970 -> trait 89: all states, including friendly ones.
                    npc.effects[17570] = (2, float('inf'))
            with patch('native_gateway_server.time.monotonic') as clock, patch(
                    'native_gateway_server.secrets.randbelow', return_value=5), patch(
                    'trial_combat.secrets.randbits', return_value=1):
                clock.return_value = 100
                if reject:
                    # 2027 also grants two independent bolt effects. Fail only the taunt.
                    grant = type(actor).grant_npc_effect
                    attempts = []

                    def grant_except_taunt(peer, scene, target, state, at, duration):
                        if state != group:
                            return grant(peer, scene, target, state, at, duration)
                        attempts.append((peer, target, duration))
                        with patch.object(type(target), 'next_serial', return_value=None) as allocate:
                            result = grant(peer, scene, target, state, at, duration)
                            if reject == 'immune':
                                allocate.assert_not_called()
                            else:
                                allocate.assert_called_once()
                            check(not result, ('unexpected taunt grant', key, reject))
                            return result

                    with patch.object(type(actor), 'grant_npc_effect', grant_except_taunt):
                        server._dispatch_world(actor, struct.pack('<BBHH22xfffQI', 0x4A, 2, key, 42,
                                                                  *fixtures.POSITION, fixtures.NAVIGATION, 17))
                        for tick in range(1, 61):
                            clock.return_value = 100 + tick * (fixtures.STEP_SECONDS + 1e-8)
                            server._poll_trial_casts()
                            check(npc.effects.get(group) == (1, 102.5) and fight.taunt == rival
                                  and fight.taunt_group == group, ('lost old lock', key, tick, fight.taunt))
                        check(attempts == [(actor, npc, seconds)], ('taunt attempts', key, len(attempts)))
                    fight.targets[owner] = fight.targets[rival] + 1
                    check(fight.select_threat_target(npc.effects, 102.46) == rival
                          and fight.select_threat_target(npc.effects, 102.5) == owner, ('old expiry', key))
                    if reject == 'immune':
                        check(npc.effects.pop(17570) == (2, float('inf')), ('lost immunity', key))
                        check(actor.grant_npc_effect(combat, npc, group, 102.5, seconds),
                              ('grant after immunity removed', key))
                    print(f'{key}: {reject} preserved rival lock')
                    continue
                server._dispatch_world(actor, struct.pack('<BBHH22xfffQI', 0x4A, 2, key, 42,
                                                          *fixtures.POSITION, fixtures.NAVIGATION, 17))
                for frame in range(1, 76):
                    clock.return_value = 100 + frame * (fixtures.STEP_SECONDS + 1e-8)
                    server._poll_trial_casts()
                    if group in npc.effects:
                        break
                check(group in npc.effects and fight.taunt == owner and fight.taunt_group == group,
                      ('cast did not lock', key, npc.effects, fight.taunt))
                until = npc.effects[group][1]
                expected = {2007: 16, 2008: 16, 2026: 1, 2027: 42}[key]
                check(frame == expected and abs(until - seconds - clock.return_value) < 1e-6,
                      ('cast timer', key, frame, until))
                for tick in range(frame + 1, 76):
                    clock.return_value = 100 + tick * (fixtures.STEP_SECONDS + 1e-8)
                    server._poll_trial_casts()
                    check(npc.effects[group][1] == until and fight.taunt == owner,
                          ('unexpected refresh or unlock', key, tick))
                rival = (99, 99)
                fight.targets[rival] = fight.targets[owner] + 1
                check(fight.select_threat_target(npc.effects, until - .04) == owner
                      and fight.select_threat_target(npc.effects, until) == rival, ('cast expiry', key))
                print(f'{key}: locked on frame {frame}, expired after {seconds}s')
        finally:
            server.stop()


def replay(tables):
    x, y, z = fixtures.POSITION
    objects = {42: dict(object_id=42, npc_name='天晶石', npc_level=1, portal_yaw=0,
                        kind='npc', template_id=35407, training_dummy=True, position_xz=(x + .5, z),
                        ground_height=y, navigation_id=hex(fixtures.NAVIGATION),
                        refresh={'fixed_respawn_seconds': 10})}
    combat = fixtures.TrialCombat(tables.manager, objects)
    player_casts(tables, combat, objects)
    player_casts(tables, combat, objects, reject='exhausted')
    player_casts(tables, combat, objects, reject='immune')
    save, _ = fixtures.practice_role(tables, 4, 133, training=True)
    server, actor = fixtures.private_scene(combat, save, objects)
    try:
        server._queue_world_preview = lambda *args: None
        with patch('native_gateway_server.time.monotonic', return_value=100):
            server._summon_soldier(actor, combat.soldiers[3092][0], 100, 3092)
            server._poll_trial_casts()
        pet = actor.soldier
        npc = combat.crystals[42]
        contact = combat.definitions[196, 6010].contact(combat.metres_per_yard)
        npc.sentry = Sentry(90, 100, 10, .1, (CounterAttack(100, contact),), (9, 9), (), (0, 0, 0))
        owner = actor.character_id, actor.client_id
        king = (*owner, pet.actor)
        # Exercise real group grants independently of skill damage and threat offsets.
        for key, effect, group, seconds in ((2007, combat.warrior_effects[2007, 1], 53, 6),
                                            (2008, combat.warrior_effects[2008, 1], 53, 6),
                                            (2026, combat.scroll_taunt, 53, 6),
                                            (2027, combat.ghost_taunt, 11272, 3)):
            check((effect.group, effect.duration) == (group, seconds), ('taunt resource', key))
            check(actor.grant_npc_effect(combat, npc, group, 90, effect.duration), ('grant', key))
            probe = SentryFight(targets={owner: 1, king: 100}, taunt=owner, taunt_group=group)
            check(probe.select_threat_target(npc.effects, 90 + seconds - .04) == owner
                  and probe.select_threat_target(npc.effects, 90 + seconds) == king
                  and probe.taunt is None and probe.taunt_group is None, ('player taunt boundary', key))
            del npc.effects[group]
        fight = combat.sentry_fights[42] = SentryFight(targets={owner: 100, king: 1}, victim=owner,
                                                      taunt=owner, taunt_group=5001)
        npc.effects[5001] = (1, 104)
        npc.effects[17570] = (2, float('inf'))
        immune_hit = TrialImpact(100.5, 42, 7268, npc.generation, soldier_actor=pet.actor)
        with patch.object(type(npc), 'next_serial', side_effect=AssertionError('immune serial allocation')):
            check(server._resolve_trial_impact(actor, combat, immune_hit, 100.5), 'immune impact delivery')
        check(npc.effects[5001] == (1, 104) and fight.taunt_group == 5001
              and fight.select_threat_target(npc.effects, 100.5) == owner, 'immune soldier stole lock')
        del npc.effects[17570]
        # Reserve every remaining serial without introducing fake state traits.
        from types import SimpleNamespace
        npc.cycles.update({(0, i): SimpleNamespace(serial=i) for i in range(2, 101)})
        check(npc.next_serial() is None, 'serial saturation')
        for at, expected in ((101, owner), (102, king)):
            impact = TrialImpact(at, 42, 7268, npc.generation, soldier_actor=pet.actor)
            check(server._resolve_trial_impact(actor, combat, impact, at), 'impact delivery')
            check(fight.taunt == expected and fight.select_threat_target(npc.effects, at) == expected,
                  ('taunt owner', at, fight.taunt))
            if expected == owner:
                check(npc.effects[5001] == (1, 104), 'failed grant replaced old timer')
                del npc.cycles[0, 100]
        check(npc.effects[5001] == (100, 107), ('retry timer', npc.effects))
        fight.targets[owner] += 1000
        check(fight.select_threat_target(npc.effects, 106.96) == king
              and fight.select_threat_target(npc.effects, 107) == owner, 'taunt expiry')
    finally:
        server.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    mount, _ = fixtures.open_configured_world(args.archive, ('mb',), service='world')
    ids = sorted({*fixtures.STARTER_TABLES, *fixtures.TRIAL_COMBAT_TABLES, *fixtures.FIELD_TABLES,
                  32, 82, 88, 102, 211})
    with mount as resources:
        replay(fixtures.TableSet.load(resources, 'mb', ids))
    print('7268: immunity, saturated grant, retry and expiry passed')
