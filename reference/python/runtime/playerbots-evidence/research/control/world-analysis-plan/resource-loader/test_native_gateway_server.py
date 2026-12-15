"""Loopback UDP integration unit tests for NativeGatewayServer and NativeGatewayClient."""

import hashlib
from pathlib import Path
import socket
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

LOADER_DIR = Path(__file__).resolve().parent
if str(LOADER_DIR) not in sys.path:
    sys.path.insert(0, str(LOADER_DIR))
sys.path[:0] = [str(LOADER_DIR.parent / name) for name in (
    "batch1-table-reader", "batch2-table-loader", "area-entry-registration", "area-resource-query", "startup-config")]
sys.path.insert(0, str(LOADER_DIR.parents[4]))

from native_gateway_server import (
    GatewayPeerSession, GatewayProtocolError, NativeGatewayClient, NativeGatewayServer, TrialCast, TrialImpact,
)
from gateway_scene import GatewayScene  # noqa: E402
from item_use_runtime import PendingItemUse
from gateway_line import GatewayLineServer, LineObservations, listen_for_line, read_test_ticket
import native_transport as nt  # noqa: E402
from player_save_codec import (
    decode_player_save, encode_player_save, grant_player_skills, read_player_bit_flags, seed_player_inventory,
)
from player_save_codec import read_player_attributes, update_player_attributes, update_player_bit_flags
from rust_position_worker import PositionCheckpoint, PositionWorkerError
from service_control_plane import RETURN_CHAR_SELECT_OPCODE
from trial_combat import Crystal, MeleeCombo, MeleeStage, TrialCombat, TrialSkill


class NativeGatewayServerTests(unittest.TestCase):
    def test_rejected_taunt_does_not_steal_existing_lock(self):
        from native_gateway_server import SentryFight, TAUNT
        server = NativeGatewayServer(world_scene=SimpleNamespace(), position_worker=Mock())
        self.addCleanup(server.stop)
        old = (1, 2)
        fight = SentryFight(targets={old: 100}, taunt=old, taunt_group=TAUNT)
        server._ensure_sentry_fight = Mock(return_value=fight)
        server._interrupt_sentry = server._record_combat_hit = Mock()
        npc = SimpleNamespace(effects={TAUNT: (1, 105)}, sentry=True, generation=1)
        buff = SimpleNamespace(group=TAUNT, family=1, duration=5)
        combat = SimpleNamespace(skills={2007: SimpleNamespace(contact_reach=2, repeat_delay=1)},
                                 crystals={42: npc}, warrior_effects={(2007, 1): buff}, effects_by_group={TAUNT: buff},
                                 extra_threat={}, in_ground_range=lambda *args: True)
        peer = SimpleNamespace(character_id=3, client_id=4, saved_entry_blob=b'', position_xyz=(0, 0, 0),
                               grant_npc_effect=Mock(return_value=False))
        with patch('native_gateway_server.read_player_skills', return_value={2007: 1}):
            server._warrior_support(peer, combat, SimpleNamespace(skill_id=2007, target=42, start_at=100), 101)
        peer.grant_npc_effect.assert_called_once()
        self.assertEqual(npc.effects, {TAUNT: (1, 105)})
        self.assertEqual(fight.select_threat_target(npc.effects, 102), old)
        self.assertEqual(fight.taunt, old)

    def test_departed_taunter_cannot_reclaim_lock_before_next_selection(self):
        from native_gateway_server import SentryFight
        owner, pet = (1, 2), (1, 2, 3)
        for source, other, group in ((owner, pet, 11272), (pet, owner, 5001)):
            effects = {5001: (1, 105), 11272: (2, 110)}
            fight = SentryFight(targets={source: 10, other: 100}, taunt=source, taunt_group=group)
            fight.drop_threat_target(other, effects)
            self.assertEqual(fight.taunt, source)
            fight.drop_threat_target(source, effects)
            self.assertIsNone(fight.taunt)
            self.assertIsNone(fight.taunt_group)
            self.assertEqual(5001 in effects, source != pet)
            self.assertIn(11272, effects)
            fight.targets.update({source: 1, other: 100})
            self.assertEqual(fight.select_threat_target(effects, 101), other)

    def test_taunt_lock_expires_independently_of_other_groups(self):
        from native_gateway_server import SentryFight
        owner, pet = (1, 2), (1, 2, 3)
        fight = SentryFight(targets={owner: 100, pet: 5}, taunt=pet, taunt_group=5001)
        effects = {5001: (1, 105), 11272: (2, 110)}
        self.assertEqual(fight.select_threat_target(effects, 104.96), pet)
        self.assertEqual(fight.select_threat_target(effects, 105), owner)
        self.assertIsNone(fight.taunt_group)
        fight.taunt, fight.taunt_group = owner, 11272
        del fight.targets[owner]
        self.assertEqual(fight.select_threat_target(effects, 106), pet)
        self.assertIsNone(fight.taunt)

    @patch('native_gateway_server.read_player_attributes', return_value={0: 1, 7: 100})
    def test_area_candidates_require_current_scene_session(self, attrs):
        from gateway_scene import GatewayScene
        world = SimpleNamespace(members={}, player_auto_ids={}, next_player_auto_id=30, trial_combat=None)
        server = NativeGatewayServer(world_scene=world, position_worker=Mock())
        self.addCleanup(server.stop)
        peer = SimpleNamespace(character_id=1, client_id=10, preview_visible={42: 'npc'}, in_world=True,
                               saved_entry_blob=b'x', position_xyz=(0, 0, 0))
        combat = SimpleNamespace(character_size=lambda model: 1)
        server.online_by_char_name['a'] = peer
        fight = SimpleNamespace(targets={(1, 10): 1})

        def candidates(**kw):
            return server._sentry_area_candidates(combat, 42, fight, **kw)

        GatewayScene.update_member(world, peer, peer.position_xyz)
        from skill_catalog import AreaCast, AreaEvent
        from skill_runtime import CastTimes
        def frozen(scene, rejoin):
            probe = AreaEvent(('1', '0', '10001', '1', '5' if scene else '1'), 2, 180)
            action = SimpleNamespace(events=(probe,), limit=1, repeats=1)
            cast = AreaCast(action, CastTimes(0, (.04,), .08), None)
            accept = Mock(side_effect=[False, True])
            def advance(now):
                return cast.advance(now, (0, 0, 0), 0, candidates(scene_players=scene), accept,
                                    in_range=lambda *args: True, count_successes=True)
            self.assertFalse(advance(.04))
            if rejoin:
                GatewayScene.leave(world, peer)
            GatewayScene.update_member(world, peer, peer.position_xyz)
            self.assertTrue(advance(.08))
            self.assertEqual(accept.call_count, 1 if rejoin else 2)
            self.assertEqual(len(cast.counts), 0 if rejoin else 1)

        def initial(mode, original):
            probe = AreaEvent(('1', '0', '10001', '1', mode), 2, 180)
            action = SimpleNamespace(events=(probe,), limit=1, repeats=1)
            cast = AreaCast(action, CastTimes(0, (.04,), .08), ((1, 10), 10), locked_auto_id=original)
            accept = Mock(return_value=True)
            self.assertTrue(cast.advance(.04, (0, 0, 0), 0, candidates(), accept,
                                         in_range=lambda *args: True, count_successes=True))
            return accept.call_count

        self.assertEqual(candidates()[(1, 10)].auto_id, 30)
        for mode in ('0', '2'):
            self.assertEqual(initial(mode, 30), 1)
        GatewayScene.leave(world, peer)
        self.assertFalse(candidates())
        GatewayScene.update_member(world, peer, peer.position_xyz)
        self.assertEqual(candidates()[(1, 10)].auto_id, 31)
        for mode in ('0', '2'):
            self.assertEqual(initial(mode, 30), 0)
        self.assertEqual(initial('1', 30), 1)
        for scene in (False, True):
            for rejoin in (False, True):
                frozen(scene, rejoin)
        peer.preview_visible.clear()
        self.assertFalse(candidates())
        self.assertTrue(candidates(ignores_terrain=True))
        self.assertTrue(candidates(scene_players=True))
        peer.preview_visible[42] = 'npc'
        GatewayScene.update_member(world, SimpleNamespace(character_id=1, client_id=11), peer.position_xyz)
        for flags in ({}, {'nearby': True}, {'scene_players': True}, {'ignores_terrain': True}):
            self.assertFalse(candidates(**flags))
        server.online_by_char_name.clear()

    def test_gateway_scope_reads_flight_at_due_time_not_poll_time(self):
        from native_gateway_server import SentryFight, SentryTarget
        from skill_catalog import AreaAction, AreaEvent, SkillMethod, ScopePose, SpatialSample
        from skill_runtime import SkillTiming
        server = NativeGatewayServer(world_scene=SimpleNamespace(), position_worker=Mock())
        self.addCleanup(server.stop)
        combat = SimpleNamespace(in_ground_range=lambda *args: True, horizontal_distance=lambda *args: 1)
        peer = SimpleNamespace(saved_entry_blob=b'')
        npc = Crystal((0, 0, 0), 1, 10000)
        target = SentryTarget(7, (1, 1, 0), 0, 1, peer, None, None, 100)
        server._sentry_area_candidates = lambda *args, **kw: {7: target}
        method = SkillMethod(1, ('',) * 16 + ('3', '4', '0'), (), target_mask=64)
        for source, flying, height, hits in ((False, False, '2', 1), (True, False, '2', 0),
                                             (False, True, '2', 0), (False, True, '6', 0), (False, True, '10', 1)):
            probe = AreaEvent(('1', '0', '10001', '1', '1', '', '', '', height), 2, 180)
            action = AreaAction(1, 0, method, SkillTiming(1, (.04,)), (probe,), 0, 2, 0, 3)
            fight = SentryFight(area_cast=action.start(100), yaw=270)
            server.scope_observer = Mock(return_value=ScopePose(source, flying, .25, 0, None, False))
            server._accept_sentry_contact = Mock(return_value=True)
            server._advance_sentry_area(combat, 42, npc, fight, peer, 101)
            server.scope_observer.assert_called_once_with(npc, probe, 100.04, target)
            self.assertEqual(server._accept_sentry_contact.call_count, hits)

        # Current positions fit the tall probe. Historical samples must replace both endpoints.
        for height, start, end, hits in (('2', 20, 21, 1), ('10', -20, -30, 0)):
            probe = AreaEvent(('1', '0', '10001', '1', '1', '', '', '', height), 2, 180)
            action = AreaAction(1, 0, method, SkillTiming(1, (.04,)), (probe,), 0, 2, 0, 3)
            fight = SentryFight(area_cast=action.start(100), yaw=270)
            sample = SpatialSample((start, 0, 0), (end, 0, 0), 90)
            server.scope_observer = Mock(return_value=ScopePose(True, False, .25, 0, None, False, spatial=sample))
            server._accept_sentry_contact = Mock(return_value=True)
            server._advance_sentry_area(combat, 42, npc, fight, peer, 101)
            self.assertEqual(server._accept_sentry_contact.call_count, hits)
            self.assertEqual(target.position, (1, 1, 0))
        with self.assertRaises(ValueError):
            SpatialSample((0, 0, 0), (1, float('nan'), 0), 0)

    def test_taunt_area_filters_recipients_before_contact(self):
        from native_gateway_server import SentryFight, SentryTarget
        from skill_catalog import AreaAction, AreaEvent, SkillMethod
        from skill_runtime import SkillTiming

        server = NativeGatewayServer(world_scene=SimpleNamespace(), position_worker=Mock())
        self.addCleanup(server.stop)
        combat = SimpleNamespace(in_ground_range=lambda *args: True, horizontal_distance=lambda *args: 1)
        peer = SimpleNamespace(saved_entry_blob=b'')
        targets = {k: SentryTarget(k, (1, 0, 0), 0, 1, peer, pet, None, 100)
                   for k, pet in ((7, None), (8, object()))}
        server._sentry_area_candidates = lambda *args, **kw: targets
        probe = AreaEvent(('1', '0', '10001', '1', '1'), 2, 180)
        for mask, expected in ((72, {7, 8}), (88, {7, 8}), (1537, set()), (64, {7}), (8, {8})):
            method = SkillMethod(1, ('',) * 16 + ('3', '4', '0'), (), target_mask=mask)
            action = AreaAction(1, 0, method, SkillTiming(1, (.04,)), (probe,), 0, 2, 0, 3)
            fight = SentryFight(area_cast=action.start(100), yaw=270)
            server._accept_sentry_contact = Mock(return_value=True)
            server._advance_sentry_area(combat, 42, Crystal((0, 0, 0), 1, 10000), fight, peer, 101)
            self.assertCountEqual([call.args[-1][0] for call in server._accept_sentry_contact.call_args_list],
                                  expected, mask)

    def test_summon_retirement_boundaries_and_exit_queue(self):
        from trial_combat import SummonLink
        # Parameterized links only: zero/blank owner grace, not full profile compilation.
        for category, lifetime, distance in ((2, 300, 36), (10, 60, 36), (99, 15, 0)):
            for cause in ('expiry', 'missing', 'dead', 'generation', 'distance'):
                with self.subTest(category=category, cause=cause):
                    master = Crystal((0, 0, 0), 1, 1000, object_id=42, size=1)
                    child = Crystal((distance + 1.5, 100, 0), 1, 500, object_id=44, size=.5)
                    deadline = 100 + lifetime
                    child.summon = SummonLink(42, master.generation, category, deadline, max_distance=distance)
                    combat = SimpleNamespace(crystals={42: master, 44: child}, sentry_fights={})
                    world = SimpleNamespace(trial_combat=combat, refresh_objects={44: {}})
                    server = NativeGatewayServer(world_scene=world, position_worker=Mock())
                    self.addCleanup(server.stop)
                    server._refresh_preview_sight = Mock()
                    peer = SimpleNamespace(preview_visible={44: 'npc'}, pending_npc_hits={44: ()},
                                           pending_npc_exits={}, loot_target=None)
                    server.online_by_char_name['pilot'] = peer
                    server._poll_trial_spawns(combat, deadline - .08)
                    self.assertIn(44, combat.crystals)
                    self.assertFalse(peer.pending_npc_exits)
                    if cause == 'missing':
                        del combat.crystals[42]
                    elif cause == 'dead':
                        master.health = 0
                    elif cause == 'generation':
                        master.generation += 1
                    elif cause == 'distance':
                        child.position = (distance + 1.51, 0, 0)
                    now = deadline if cause == 'expiry' else deadline - .04
                    server._poll_trial_spawns(combat, now)
                    if cause == 'distance' and not distance:
                        self.assertIn(44, combat.crystals)
                        self.assertFalse(peer.pending_npc_exits)
                        continue
                    self.assertNotIn(44, combat.crystals)
                    self.assertNotIn(44, world.refresh_objects)
                    self.assertNotIn(44, peer.pending_npc_hits)
                    self.assertEqual(peer.pending_npc_exits.pop(44), 2)
                    server._poll_trial_spawns(combat, deadline + 1)
                    self.assertFalse(peer.pending_npc_exits)

    def test_present_corpse_transfers_independent_shot_once(self):
        from native_gateway_server import SentryFight
        child = Crystal((1, 0, 0), 1, 500, object_id=44)
        child.die(110, None)
        combat = SimpleNamespace(crystals={44: child}, released_units={})
        shot = SimpleNamespace(swing_at=112)
        fight = SentryFight(projectiles=[shot])
        for _ in range(2):
            NativeGatewayServer._detach_sentry_units(combat, 44, child, fight)
        self.assertEqual(combat.released_units[44][1].projectiles, [shot])
        self.assertFalse(fight.projectiles)

    def test_expired_summon_releases_grasp_before_fight_removal(self):
        from native_gateway_server import SentryFight
        from trial_combat import SummonLink
        child = Crystal((1, 0, 0), 1, 500, object_id=44)
        child.summon = SummonLink(42, 1, 69, 110)
        entry = (1, 120)
        owner = SimpleNamespace(client_id=3, timed_buffs={77: entry}, saved_entry_blob=None, in_world=False)
        target = SimpleNamespace(peer=owner, pet=None, generation=3)
        fight = SentryFight(grasp=SimpleNamespace(target=target, group=77, entry=entry))
        shot = SimpleNamespace(swing_at=112)
        fight.projectiles.append(shot)
        prior = SentryFight(projectiles=[SimpleNamespace(swing_at=113)])
        combat = SimpleNamespace(crystals={44: child}, sentry_fights={44: fight}, released_units={44: (child, prior)})
        world = SimpleNamespace(trial_combat=combat, refresh_objects={44: {}})
        server = NativeGatewayServer(world_scene=world, position_worker=Mock())
        self.addCleanup(server.stop)
        server._refresh_preview_sight = Mock()
        for now in (110, 111):
            server._poll_trial_spawns(combat, now)
        self.assertFalse(owner.timed_buffs)
        self.assertIsNone(fight.grasp)
        self.assertFalse(combat.sentry_fights)
        self.assertFalse(combat.crystals)
        self.assertFalse(combat.released_units)
        self.assertEqual(len(prior.projectiles), 1)  # no merge into an unresolvable source

    def test_dismiss_limit_counts_matching_children_in_creation_order(self):
        from trial_combat import SummonLink
        server = NativeGatewayServer(world_scene=Mock(), position_worker=Mock())
        self.addCleanup(server.stop)
        master = Crystal((0, 0, 0), 1, 1000, object_id=42)
        combat = SimpleNamespace(crystals={42: master})
        for actor, category in ((53, 70), (52, 69), (49, 70), (45, 69), (50, 69)):
            child = Crystal((1, 0, 0), 1, 500, object_id=actor)
            child.summon = SummonLink(42, master.generation, category, 110)
            combat.crystals[actor] = child
        # Summon_Del compares the incremented count to the limit (0x9233d8).
        for limit, expected in ((1, [52]), (2, [52, 45]), (0, [52, 45, 50])):
            server._retire_sentry_summon = Mock()
            server._dismiss_sentry_summons(combat, master, 69, limit, 2, 100)
            self.assertEqual([c.args[0] for c in server._retire_sentry_summon.call_args_list], expected)

    def test_stale_master_cannot_dismiss_replacement_summons(self):
        from trial_combat import SummonLink
        server = NativeGatewayServer(world_scene=Mock(), position_worker=Mock())
        self.addCleanup(server.stop)
        stale, current = [Crystal((0, 0, 0), 1, 1000, object_id=42) for _ in range(2)]
        child = Crystal((1, 0, 0), 1, 500, object_id=44)
        child.summon = SummonLink(42, current.generation, 69, 110)
        combat = SimpleNamespace(crystals={42: current, 44: child})
        server._retire_sentry_summon = Mock()
        server._dismiss_sentry_summons(combat, stale, 69, 0, 2, 100)
        server._retire_sentry_summon.assert_not_called()
        server._dismiss_sentry_summons(combat, current, 69, 0, 2, 100)
        server._retire_sentry_summon.assert_called_once_with(44, child, 100, targets=combat.crystals, reason=2)

    def test_summon_death_clears_follow_and_counts_only_live_link_once(self):
        from trial_combat import SummonLink
        for reason, at, generation, counts in ((1, 109, 0, True), (1, 110, 0, False),
                                                (1, 109, 1, False), (2, 109, 0, False)):
            with self.subTest(reason=reason, at=at, generation=generation):
                master = Crystal((0, 0, 0), 1, 1000, object_id=42)
                child = Crystal((1, 0, 0), 1, 500, object_id=44)
                counter = Mock()
                child.summon = SummonLink(42, master.generation + generation, 69, 110, counter,
                                          follow_distance=2)
                child.follow_motion = Mock()
                for _ in range(2):
                    child.die(at, None, targets={42: master}, reason=reason)
                self.assertIsNone(child.follow_motion)
                if counts:
                    counter.apply.assert_called_once_with(master)
                else:
                    counter.apply.assert_not_called()

    def test_follow_stops_once_when_master_loses_sentry(self):
        import struct
        from trial_combat import SummonLink
        server = NativeGatewayServer(world_scene=Mock(), position_worker=Mock())
        self.addCleanup(server.stop)
        master = Crystal((10, 0, 0), 1, 1000, object_id=42)
        child = Crystal((1, 2, 3), 7, 500, object_id=44)
        child.summon = SummonLink(42, master.generation, 69, 110, follow_distance=2)
        combat = SimpleNamespace(crystals={42: master, 44: child}, sentry_fights={})
        server.online_by_char_name['pilot'] = SimpleNamespace(in_world=True, preview_visible={44: 'npc'})
        server._broadcast_npc_action = Mock()
        child.follow_motion = motion = Mock()
        master.sentry = None
        for now in (100, 101):
            server._follow_idle_summon(combat, 44, child, now)
        motion.advance.assert_not_called()
        self.assertIsNone(child.follow_motion)
        server._broadcast_npc_action.assert_called_once_with(
            44, struct.pack('<BBHBfffQf', 0x71, 0x81, 44, 8, *child.position, child.navigation, .21))

    def test_summon_target_seed_is_not_shared_threat(self):
        from native_gateway_server import SentryFight
        player, pet = (1, 2), (1, 2, 77)
        master = SentryFight(targets={player: 300, pet: 4}, yaw=90, victim=pet, taunt=pet, taunt_group=53)
        child = SentryFight.for_summon(master, SimpleNamespace(share_hate=True), 100)
        master.targets.clear()
        self.assertEqual(child.targets, {player: 10, pet: 10})
        self.assertEqual((child.yaw, child.ready, child.local_search), (90, 100, False))
        self.assertEqual((child.victim, child.taunt, child.taunt_group, child.attack), (None,) * 4)
        action = object()
        local = SimpleNamespace(share_hate=False, sentry=SimpleNamespace(choices=[SimpleNamespace(action=action)]))
        seeker = SentryFight.for_summon(child, local, 101)
        self.assertEqual(seeker.targets, {})
        self.assertTrue(seeker.local_search)
        self.assertIs(seeker.attack, action)

    def test_summon_id_failure_preserves_existing_child(self):
        from trial_combat import SummonLink
        world = SimpleNamespace(refresh_objects={43: {}}, player_auto_ids={1: 75})
        server = NativeGatewayServer(world_scene=world, position_worker=Mock())
        self.addCleanup(server.stop)
        master = Crystal((0, 0, 0), 1, 1000, object_id=42)
        child = Crystal((0, 0, 0), 1, 500, object_id=44)
        child.summon = SummonLink(42, master.generation, 69, 110)
        combat = SimpleNamespace(crystals={42: master, 44: child})
        spec = SimpleNamespace(category=69, limit=1, requires_combat=False, replace_oldest=True)
        server._dismiss_sentry_summons = Mock()
        for actor in (0, 43, 44, 75, 65536):
            world.next_player_auto_id = actor
            with self.assertRaisesRegex(ValueError, 'unavailable summon id'):
                server._spawn_sentry_summon(combat, master, None, 100, spec, master.position)
            server._dismiss_sentry_summons.assert_not_called()
            self.assertEqual(world.next_player_auto_id, actor)
        world.next_player_auto_id = 76
        world.preview_navigation_id = lambda point: 1
        combat.manager = Mock()
        combat.manager.table.return_value.row.return_value.cells = ('child', '', '', '', '', '1')
        combat.create_target = Mock(side_effect=ValueError('invalid child'))
        spec.template, spec.sentry = 1, SimpleNamespace(level=1)
        spec.alias, spec.title_format, spec.follow_steps = '', '', 0
        with self.assertRaisesRegex(ValueError, 'invalid child'):
            server._spawn_sentry_summon(combat, master, SimpleNamespace(yaw=0), 100, spec, master.position)
        server._dismiss_sentry_summons.assert_not_called()
        self.assertEqual(world.next_player_auto_id, 76)
        self.assertNotIn(76, combat.crystals)
        world.next_player_auto_id = 65536
        spec.replace_oldest = False
        server._spawn_sentry_summon(combat, master, None, 100, spec, master.position)
        server._dismiss_sentry_summons.assert_not_called()

    def test_contact_defense_requires_committed_area_hit(self):
        from combat_effects import SelfState
        from native_gateway_server import SentryFight, SentryTarget
        from skill_catalog import AreaAction, AreaEvent
        from skill_runtime import SkillTiming

        server = NativeGatewayServer(world_scene=SimpleNamespace(), position_worker=Mock())
        self.addCleanup(server.stop)
        combat = SimpleNamespace(in_ground_range=lambda *args: True, effects_by_group={5002: object()})
        method = SimpleNamespace(row=[''] * 16 + ['3', '4', '0'], scene_players=False,
                                 allows_hostile=lambda **kw: True)
        probe = AreaEvent(('1', '0', '10001', '1', '1'), 2, 180,
                          contact_defense=SelfState(5002, 5, 0, 0, 15002))
        action = AreaAction(1, 0, method, SkillTiming(1, (.04,)), (probe,), 0, 2, 0, 3)
        peer = SimpleNamespace(saved_entry_blob=b'')
        target = SentryTarget(7, (1, 0, 0), 0, 1, peer, None, None, 100)
        server._sentry_area_candidates = lambda *a, **kw: {7: target}
        for committed in (False, True):
            npc = Crystal((0, 0, 0), 1, 10000)
            fight = SentryFight(area_cast=action.start(100), yaw=270)
            def accept(combat, npc, fight, candidates, index, at, lock):
                if committed:
                    fight.committed_hit = index, lock
                return True
            server._accept_sentry_contact = Mock(return_value=False)
            server._advance_sentry_area(combat, 42, npc, fight, peer, 100.03)
            server._accept_sentry_contact.assert_not_called()
            server._advance_sentry_area(combat, 42, npc, fight, peer, 100.04)
            server._accept_sentry_contact.assert_called_once()
            self.assertNotIn(5002, npc.effects)
            server._accept_sentry_contact = Mock(side_effect=accept)
            server._advance_sentry_area(combat, 42, npc, fight, peer, 100.5)
            server._accept_sentry_contact.assert_called_once()
            self.assertEqual(5002 in npc.effects, committed)
            if committed:
                self.assertAlmostEqual(npc.effects[5002][1], 105.04)

    def test_unit_push_uses_previous_probe_until_all_recipients_commit(self):
        from native_gateway_server import SentryField, SentryTarget
        from skill_catalog import AreaAction, AreaEvent
        from skill_runtime import SkillTiming, TargetShift

        server = NativeGatewayServer(world_scene=SimpleNamespace(
            straight_ground_move=lambda peer, origin, point: (point, 1)), position_worker=Mock())
        self.addCleanup(server.stop)
        combat = SimpleNamespace(metres_per_yard=.25, push_speed=.25)
        npc = SimpleNamespace(position=(10, 0, 0), generation=1, health=100)
        method = SimpleNamespace(row=[""] * 16 + ["3", "4", "0"], allows_hostile=lambda **kw: True,
                                 target_shift=lambda: TargetShift("push", 4))
        probe = AreaEvent(("1", "1", "10001", "25", "1"), 2, 180)
        action = AreaAction(1, 0, method, SkillTiming(2, (0, 1, 2)), (probe,) * 3, 0, 2, 0, 3)
        field = SentryField(action.start(100), 1, (0, 0, 0), 270, 100, False, None, None,
                            probe_points=((0, 0, 0), (2, 0, 0), (2, 0, 0)))
        fight = SimpleNamespace(fields=[field])
        victim = SimpleNamespace(position_xyz=(1, 0, 0), guard_since=None, posture=None, rust_position=1)
        targets = {k: SentryTarget(k, victim.position_xyz, 0, 1, victim, None, None, 100) for k in (1, 2)}
        server._sentry_area_candidates = lambda *a, **kw: targets
        attempts = []

        def accept(combat, npc, effect, candidates, index, at, lock):
            effect.swing_at = at
            _, (_, point, _) = server._plan_sentry_posture(combat, npc, effect, victim, {})
            attempts.append((index, lock[0], point[0]))
            return len(attempts) != 4

        server._accept_sentry_contact = accept
        server._poll_sentry_fields(combat, 42, npc, fight, 101)
        self.assertEqual(field.last_probe, (0, 0, 0))
        server._poll_sentry_fields(combat, 42, npc, fight, 102)
        self.assertFalse(fight.fields)
        self.assertEqual(attempts, [(0, 1, 2), (0, 2, 2), (1, 1, 2), (1, 2, 2), (1, 2, 2),
                                    (2, 1, 0), (2, 2, 0)])

    def test_training_restart_rolls_back_position_if_replacing_save_fails(self):
        worker = Mock()
        worker.candidate.return_value = PositionCheckpoint(1, 9, (658, 348, 466))
        worker.enter.return_value = PositionCheckpoint(2, 9, (658, 348, 466))
        worker.move.return_value = PositionCheckpoint(2, 10, (662, 348, 469))
        world = SimpleNamespace(practice_sentries=True, members={}, refresh_objects={77: "existing"},
                                resolve_entry=lambda _: {"xyz": (662, 348, 469)})
        srv = NativeGatewayServer(world_scene=world, position_worker=worker)
        self.addCleanup(srv.stop)
        targets = {42: Crystal((1, 0, 1), 1, 10000, training_dummy=True)}
        with patch.object(srv.control_plane, "write_v11_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                srv.restart_training(b"new", {42: "dummy"}, targets)
        worker.move.assert_called_with(90001, worker.move.return_value, (658, 348, 466))
        worker.leave.assert_called_once_with(90001, worker.enter.return_value)
        self.assertEqual(world.refresh_objects, {77: "existing"})

    def test_training_switch_retries_the_same_request_while_windows_has_it_open(self):
        import json
        from start_field_practice import publish_career_request

        with tempfile.TemporaryDirectory() as temp:
            status = Path(temp) / "live.json"
            target = status.with_name("switch.json")
            target.write_bytes(b"{}")
            replace, attempts = Path.replace, []

            def locked_once(src, dst):
                attempts.append(src.read_bytes())
                if len(attempts) == 1:
                    raise PermissionError
                return replace(src, dst)

            with patch.object(Path, "replace", locked_once), patch("start_field_practice.time.sleep"):
                token = publish_career_request(status, 4)
            self.assertEqual(attempts, [target.read_bytes()] * 2)
            self.assertEqual(json.loads(target.read_bytes()), {"request": token, "career": 4})
            with patch.object(Path, "replace", side_effect=PermissionError), patch("start_field_practice.time.sleep"):
                with self.assertRaises(PermissionError):
                    publish_career_request(status, 1)
            self.assertEqual(target.read_bytes(), attempts[0])
            self.assertEqual(list(Path(temp).glob("*.tmp")), [])

    def test_training_reports_survive_transient_windows_read_locks(self):
        from start_field_practice import read_session_report
        from verify_original_client_entry import wait_for_status

        path = Mock()
        path.read_bytes.side_effect = [PermissionError, b'{"career":4}']
        path.read_text.side_effect = [FileNotFoundError, PermissionError, '{"career":4}']
        gateway = Mock(returncode=None)
        gateway.poll.return_value = None
        with patch("time.sleep"):
            self.assertEqual(read_session_report(path), {"career": 4})
            self.assertEqual(wait_for_status(path, gateway, lambda d: d["career"] == 4, 1), {"career": 4})

    def test_training_request_is_idempotent_and_only_accepts_valid_careers(self):
        from training_roster import TrainingRoster
        import json

        roster = TrainingRoster.__new__(TrainingRoster)
        roster.run = None
        roster.roles = {1: b"first", 2: b"second"}
        roster.result = {"request": None, "career": 1}
        roster.targets = {42: Crystal((1, 0, 1), 1, 10000, training_dummy=True)}
        roster.objects = {}
        server = Mock()
        with tempfile.TemporaryDirectory() as temp:
            roster.request = Path(temp) / "switch.json"
            for i, key in enumerate((True, 11, "../2", 2)):
                roster.request.write_text(json.dumps(dict(request=str(i) * 32, career=key)))
                self.assertEqual(roster.poll(server)["career"], 2 if i == 3 else 1)
                roster.poll(server)
        server.restart_training.assert_called_once_with(b"second", {}, roster.targets)
        self.assertIsNot(server.restart_training.call_args.args[2][42], roster.targets[42])

    def test_challenge_display_uses_current_hp_rule_and_reports_incomplete_choices(self):
        from boss_practice import BossRun
        from field_combat import FightRule, RuleOption
        from switch_career import progress_text

        rules = (FightRule(1, 10, 70, 95, (RuleOption(100, -804),)),
                 FightRule(1, 10, 40, 70, (RuleOption(100, -805, error="missing member"),)),
                 FightRule(1, 10, 0, 40, (RuleOption(100, 12510, error="missing search"),)))
        npc = Crystal((1, 0, 1), 1, 10000, sentry=SimpleNamespace(rules=rules))
        run = BossRun(None, 42, 8, 0)

        def display(hp):
            npc.health = hp
            targets = {42: npc}
            return progress_text(dict(stage=8, progress=run.progress(targets, 100),
                                      conditions=run.conditions(targets)))

        self.assertIn("生命降至 95%", display(10000))
        self.assertNotIn("待接入", display(9500))
        self.assertIn("70% < 生命 ≤ 95%  ·  本段招式已接入", display(7001))
        self.assertIn("40% < 生命 ≤ 70%  ·  待接入组合 805", display(7000))
        self.assertIn("待接入技能 12510", display(4000))
        self.assertNotIn("待接入", display(0))

    def test_sneeze_tip_only_during_the_active_fight(self):
        from switch_career import progress_text

        active = dict(phase="active", hp=5500, max_hp=10000)
        text = progress_text(dict(stage=13, progress=active))
        self.assertIn("喷嚏", text)
        self.assertIn("冰雨减速可驱散", text)
        self.assertIn("80% 最大生命", text)
        self.assertNotIn("冰雨", progress_text(dict(stage=14, progress=active)))
        self.assertIn("1.2 秒后按闪避", text)
        self.assertNotIn("喷嚏", progress_text(dict(stage=14, progress=active)))
        self.assertNotIn("喷嚏", progress_text(dict(stage=13, progress=dict(phase="loot", seconds=10))))

    def test_wolf_tip_only_during_the_active_fight(self):
        from switch_career import progress_text

        active = dict(phase="active", hp=5500, max_hp=10000)
        text = progress_text(dict(stage=14, progress=active))
        self.assertIn("恐惧 8 秒", text)
        self.assertIn("法力上限的 90%", text)
        self.assertIn("普攻", text)
        self.assertNotIn("狼嚎", progress_text(dict(stage=13, progress=active)))
        for phase in ("loot", "cleanup", "cleared"):
            self.assertNotIn("吸魂", progress_text(dict(stage=14, progress=dict(phase=phase, seconds=5))))

    def test_boss_selection_replay_and_return_to_training(self):
        from boss_practice import AUTO, BOSSES, power_at
        from start_field_practice import publish_career_request
        from switch_career import progress_text
        from training_roster import TrainingRoster

        worker = Mock()
        worker.candidate.return_value = PositionCheckpoint(1, 9, (658, 348, 466))
        worker.enter.return_value = PositionCheckpoint(2, 9, (658, 348, 466))
        worker.move.return_value = PositionCheckpoint(2, 10, (662, 348, 469))
        combat = SimpleNamespace(crystals={}, sentry_fights={}, released_units={})
        def table(index):
            def row(key):
                cells = ((dict(BOSSES)[key], key, 0, 0, "11", "21") if index == 82
                         else ("", "90", *(0 for _ in range(22)), "5000"))
                return SimpleNamespace(cells=cells)
            return SimpleNamespace(row=row)
        combat.manager = SimpleNamespace(table=table)
        combat.create_target = lambda key, obj: Crystal((1, 0, 1), 1, 5000, sentry=SimpleNamespace(rules=()))
        world = SimpleNamespace(practice_sentries=True, members={}, refresh_objects={}, pending_respawns={},
                                trial_combat=combat, resolve_entry=lambda _: {"xyz": (662, 348, 469)})
        server = NativeGatewayServer(world_scene=world, position_worker=worker)
        self.addCleanup(server.stop)
        original = update_player_attributes(encode_player_save(), {3: 10, 4: 100, 5: 20, 7: 1000, 33: 2, 42: 2})
        roster = TrainingRoster.__new__(TrainingRoster)
        roster.roles = {2: original}
        roster.result = {"request": None, "career": 2}
        roster.run = None
        roster.targets = {42: Crystal((1, 0, 1), 1, 10000, training_dummy=True)}
        roster.objects = {42: dict(training_dummy=True, npc_name="练功木桩", position_xz=(1, 1),
                                   ground_height=0, area_id=243, portal_yaw=0, navigation_id="0x1")}
        with tempfile.TemporaryDirectory() as temp, patch.object(server.control_plane, "write_v11_save") as write:
            roster.request = Path(temp) / "switch.json"
            status = Path(temp) / "live.json"
            for count, stage in enumerate((1, 14, 14, 3), 1):
                combat.released_units[42] = object()
                publish_career_request(status, 2, stage=stage, boost=AUTO)
                result = roster.poll(server)
                self.assertFalse(combat.released_units)
                self.assertIsNone(result["error"])
                self.assertEqual(result["stage"], stage)
                self.assertEqual(world.refresh_objects[world.boss_run.actor]["template_id"], BOSSES[stage-1][0])
                self.assertEqual(len(combat.crystals), 1)
                attrs = read_player_attributes(write.call_args.args[1])
                self.assertEqual(attrs[3], 10 + power_at(AUTO, stage))
                self.assertEqual(attrs.get(8, 0), 0)
                text = progress_text(roster.poll(server))
                self.assertIn("生命 5,000 / 5,000", text)
                health = 600 if stage >= 13 else 200
                self.assertEqual(attrs[7], 1000 + health * 10000)
                self.assertEqual(attrs[4], 100 + health * 1000)
                self.assertIn(f"随关强化  ·  生命 +{health} 万，力量、元神各 +{power_at(AUTO, stage):,}", text)
                self.assertNotIn("选招条件", text)
                active = dict(result, conditions={"ready": 1, "total": 3})
                self.assertIn("首领选招条件已接入 1/3", progress_text(active))
                self.assertIn("原属性  ·  换场不补给", progress_text(dict(active, boost=0)))
                self.assertIn("生命 +10 万，力量、元神各 +5,000", progress_text(dict(active, boost=1)))
                self.assertNotIn("随关强化", progress_text(dict(active, boost=None)))
                self.assertEqual(write.call_count, count)
                target = combat.crystals[world.boss_run.actor]
                target.health = 0
                target.remove_at = 130
                target.rolled_drops = ((1, 1),)
                with patch("training_roster.time.monotonic", return_value=105.2):
                    self.assertIn("可拾取掉落，剩余 25 秒", progress_text(roster.poll(server)))
                    target.looted = True
                    target.remove_at = 110
                    phrase = "结束挑战" if stage == len(BOSSES) else "换场"
                    self.assertIn("5 秒后" + phrase, progress_text(roster.poll(server)))
                combat.crystals.clear()
                result = roster.poll(server)
                self.assertIsNone(result["conditions"])
                self.assertEqual(result["cleared"], stage == len(BOSSES))
                self.assertIn("本次挑战完成" if result["cleared"] else "等待换场补给", progress_text(result))
            for stage, boost in ((True, 1), (15, 1), (1, -1), (1, True)):
                publish_career_request(status, 2, stage=stage, boost=boost)
                self.assertTrue(roster.poll(server)["error"])
                self.assertEqual(write.call_count, 4)
                self.assertEqual(world.boss_run.stage, 3)
            publish_career_request(status, 2)
            self.assertEqual(roster.poll(server)["stage"], 0)
            self.assertEqual(progress_text(roster.result), "")
            self.assertIsNone(world.boss_run)
            self.assertTrue(combat.crystals[42].training_dummy)
            write.assert_called_with("90001", original)

    def test_dummy_repeated_hits_preserve_stance_and_motion_until_idle(self):
        worker = Mock()
        worker.settle_fight.return_value = False
        dummy = Crystal((1, 0, 1), 1, 10000, training_dummy=True)
        combat = SimpleNamespace(crystals={46: dummy}, character_appearance=lambda model: {23: "90", 38: "70"})
        world = SimpleNamespace(player_auto_ids={1: 75}, trial_combat=combat)
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        srv.online_by_char_name["pilot"] = peer
        peer.senders = {0: nt.SafeSender(1)}
        peer.rust_position = PositionCheckpoint(1, 0, (0, 0, 0))
        peer.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57})
        motion = peer.manual_motion = SimpleNamespace(speed=.09, skill_movement=False)
        combat.hit = lambda *a, **kw: (peer.saved_entry_blob, dummy.health - 10, [], [], False)
        packets = []
        srv._queue_world_preview = lambda p, body: packets.append(body)
        with patch("native_gateway_server.time.monotonic") as clock:
            for now in range(100, 110):
                srv._resolve_trial_impact(peer, combat, TrialImpact(now, 46, 3007, 0), now)
                clock.return_value = now + .99
                srv._poll_fight_status()
                self.assertTrue(peer.in_fight)
                self.assertIs(peer.manual_motion, motion)
                self.assertAlmostEqual(motion.speed, .07)
            self.assertEqual([p[5] for p in packets], [1])
            worker.fight_hit.assert_not_called()
            worker.settle_fight.assert_not_called()
            clock.return_value = 114
            srv._poll_fight_status()
            self.assertFalse(peer.in_fight)
            self.assertAlmostEqual(motion.speed, .09)
            self.assertEqual([p[5] for p in packets], [1, 0])

    def test_training_attribute_baseline_is_private_ordered_and_once_only(self):
        srv = NativeGatewayServer(world_scene=SimpleNamespace(practice_sentries=True))
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.senders[0] = SimpleNamespace(base=0, next_sequence=9, window=10)
        srv._queue_world_preview = Mock()
        peer.pending_trial_cast = SimpleNamespace(skill_id=2025, started=True)
        peer.senders[0].base = 1
        srv._prime_training_attributes(peer, 94)  # ordinary session
        peer.needs_training_baseline = True
        peer.pending_trial_cast = None
        srv._prime_training_attributes(peer, 94)  # login traffic alone cannot trigger it
        peer.pending_trial_cast = SimpleNamespace(skill_id=2025, started=True)
        peer.pending_trial_cast.started = False
        srv._prime_training_attributes(peer, 94)  # accepted, waiting for first broadcast
        peer.pending_trial_cast.started = True
        peer.senders[0].base = 0
        srv._prime_training_attributes(peer, 94)  # no room for the remove
        self.assertEqual(peer.state_cursor, 0)
        srv._queue_world_preview.assert_not_called()
        peer.senders[0].base = 1
        srv._prime_training_attributes(peer, 94)
        srv._prime_training_attributes(peer, 94)
        self.assertEqual([c.args for c in srv._queue_world_preview.call_args_list], [
            (peer, struct.pack("<BBHBHHQii", 0x71, 0x8F, 94, 0, 16418, 1, 0, -2, 0)),
            (peer, struct.pack("<BBHBHH", 0x71, 0x8F, 94, 1, 16418, 1))])
        self.assertFalse(peer.timed_buffs or peer.visible_buffs)
        self.assertFalse(peer.needs_training_baseline)
        self.assertEqual(srv._state_slot(peer), 2)

    def test_training_attribute_baseline_does_not_follow_an_existing_buff(self):
        srv = NativeGatewayServer()
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.senders[0] = SimpleNamespace(base=0, next_sequence=0, window=10)
        peer.needs_training_baseline = True
        peer.pending_trial_cast = SimpleNamespace(skill_id=2025, started=True)
        peer.timed_buffs[1548] = 1, 610
        srv._queue_world_preview = Mock()
        srv._prime_training_attributes(peer, 94)
        self.assertFalse(peer.needs_training_baseline)
        srv._queue_world_preview.assert_not_called()

    def test_status_capacity_rejects_refresh_and_upgrade_without_phantom_resistance(self):
        from combat_effects import AttributeStack, CombatEffect

        server = NativeGatewayServer()
        self.addCleanup(server.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        npc = Crystal((0, 0, 0), 1, 100)
        combat = SimpleNamespace(effects_by_group={})
        initial = CombatEffect(11, 11, 30, {}, -20)
        next_tier = CombatEffect(111, 11, 30, {}, -40)
        stack = AttributeStack(initial, {11: next_tier}, 0, 1)
        combat.manager = SimpleNamespace(table=lambda _: SimpleNamespace(
            row=lambda _: SimpleNamespace(cells=[""] * 32)))
        full = {i: (i, 100) for i in range(1, 101)}
        npc.effects.update(full)
        peer.timed_buffs.update(full)
        with patch("native_gateway_server.state_duration", return_value=25) as player_duration, \
                patch.object(npc, "effect_duration", return_value=25) as npc_duration:
            for active, grant in (
                    (peer.timed_buffs, lambda g, s: server._grant_player_effect(peer, combat, g, 10, s)),
                    (npc.effects, lambda g, s: peer.grant_npc_effect(combat, npc, g, 10, s))):
                self.assertFalse(grant(11, 30))
                self.assertFalse(stack.apply(combat, active, 10, grant))
                self.assertEqual(active, full)
            self.assertFalse(peer.pending_resists or combat.effects_by_group)
            player_duration.assert_not_called()
            npc_duration.assert_not_called()
            del npc.effects[57]
            self.assertTrue(stack.apply(combat, npc.effects, 10,
                                        lambda g, s: peer.grant_npc_effect(combat, npc, g, 10, s)))
            self.assertEqual(npc.effects[111], (57, 35))
            self.assertNotIn(11, npc.effects)
            self.assertEqual(list(peer.pending_resists), [(npc.object_id, npc.generation, 5)])

    def test_buff_slots_skip_live_states_at_wraparound(self):
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.state_cursor = 99
        peer.seal_group, peer.seal_serial = 75, 100
        peer.sword_state = 66, 1
        peer.self_group, peer.self_serial = 12004, 2
        peer.timed_buffs[12145] = 3, 101
        self.assertEqual(NativeGatewayServer._state_slot(peer), 4)

    def test_sword_approach_moves_the_rust_position_before_starting_the_skill(self):
        combat = TrialCombat.__new__(TrialCombat)
        combat.skills = {3001: TrialSkill(1.5, 0, 0, 0, 0, 0, 0, 0.32, 0)}
        combat.crystals = {48: Crystal((6, 0, 0), 16, 11, size=0.4)}
        combat.character_size = Mock(return_value=0.3)
        combat.character_appearance = Mock(return_value={22: "35", 23: "90", 38: "70"})
        world = SimpleNamespace(trial_combat=combat, player_auto_ids={1: 75},
                                approach_path=lambda peer, old, xyz: (old, xyz),
                                straight_ground_move=Mock(side_effect=lambda peer, old, xyz: (xyz, 16)),
                                preview_navigation_id=Mock(return_value=16), update_member=Mock())
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True)
        self.addCleanup(srv.stop)
        srv.position_worker = Mock()
        srv.position_worker.move.side_effect = lambda role, old, xyz: PositionCheckpoint(1, old.revision + 1, xyz)
        srv._queue_world_preview = Mock()
        srv._refresh_preview_sight = Mock()
        srv._begin_trial_cast = Mock(return_value=True)
        actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        actor.senders = {0: nt.SafeSender(1)}
        actor.preview_visible = {48: "npc"}
        actor.rust_position = PositionCheckpoint(1, 0, (0, 0, 0))
        actor.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57})
        srv.online_by_char_name["pilot"] = actor

        actor.move_method = 0
        self.assertTrue(srv._begin_trial_approach(actor, combat, 48, 100, 3001))
        self.assertEqual(srv._queue_world_preview.call_args.args[1][:5], bytes.fromhex("71814b0001"))
        srv._advance_trial_approach(actor, combat, 100.199)
        srv.position_worker.move.assert_not_called()
        srv._advance_trial_approach(actor, combat, 100.2)
        self.assertAlmostEqual(actor.position_xyz[0], 0.175)
        srv._advance_trial_approach(actor, combat, 100.24)
        self.assertEqual(actor.rust_position.revision, 1)
        srv._begin_trial_cast.assert_not_called()
        srv._advance_trial_approach(actor, combat, 104.599)
        self.assertAlmostEqual(actor.position_xyz[0], 3.85)
        srv._begin_trial_cast.assert_not_called()
        srv._advance_trial_approach(actor, combat, 104.6)
        self.assertAlmostEqual(actor.position_xyz[0], 4.019, places=5)
        self.assertIsNone(actor.trial_approach)
        self.assertEqual(srv._queue_world_preview.call_args.args[1][:5], bytes.fromhex("71814b0008"))
        srv._begin_trial_cast.assert_called_once_with(actor, {"skill_id": 3001, "target_id": 48}, 104.6, repeat=True)

        actor.position_xyz = [0, 0, 0]
        world.straight_ground_move.side_effect = ValueError("blocked")
        self.assertFalse(srv._begin_trial_approach(actor, combat, 48, 105, 3001))
        self.assertIsNone(actor.trial_approach)

    def test_melee_combines_distinct_hit_steps_and_movement_stops_the_next_hit(self):
        for lucky in (False, True):
            with self.subTest(lucky=lucky):
                combo = MeleeCombo(
                    (MeleeStage(2, 0.4, 0.28, 30, 2.25, 180), MeleeStage(3, 0.6, 0.4, 50, 2.25, 180),
                     MeleeStage(5, 1.24, 0.48, 100, 5.0, 180)),
                    MeleeStage(6, 1.36, 0.6, 80, 1.75, 120), 0.04, 0.04, 1)
                combat = TrialCombat.__new__(TrialCombat)
                combat.critical_draw = lambda limit: limit - 1
                combat.skills = {3001: TrialSkill(1.5, 0, 0, 0, 0, 0, 0, 0.32, 0, melee=combo)}
                combat.crystals = {48: Crystal((1, 0, 0), 16, 11, physical_defense=3)}
                combat.character_size = Mock(return_value=0.3)
                combat.can_cast = Mock(return_value=True)
                combat.cast_method_jump = Mock(return_value=lucky)
                combat.levels = {1: SimpleNamespace(physical_factor=11)}
                combat.physical_noncritical = Mock(side_effect=(1, 3, 7))
                world = SimpleNamespace(trial_combat=combat, player_auto_ids={1: 75},
                                        preview_navigation_id=lambda xyz: 16)
                srv = NativeGatewayServer(world_scene=world, preview_world_entry=True)
                self.addCleanup(srv.stop)
                actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
                actor.senders = {0: nt.SafeSender(1)}
                actor.preview_visible = {48: "npc"}
                actor.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57, 1: 1})
                srv.online_by_char_name["pilot"] = actor
                srv._queue_world_preview = Mock()

                def poll(at):
                    with patch("native_gateway_server.time.monotonic", return_value=at):
                        srv._poll_trial_casts()

                with patch("trial_combat.flat_equipment_attributes", return_value={0: 0, 14: 8}):
                    self.assertTrue(srv._begin_trial_cast(actor, {"skill_id": 3001, "target_id": 48}, 100))
                    for at in (100.04, 100.359, 100.361, 100.481, 100.882, 101.082, 101.124):
                        poll(at)
                    self.assertEqual(combat.crystals[48].health, 7)
                    if lucky:
                        srv._interrupt_trial_cast(actor)
                    poll(101.73)

                packets = [call.args[1] for call in srv._queue_world_preview.call_args_list]
                self.assertEqual([body[8] for body in packets if body[1] == 0x88], [0, 0x86] if lucky else [0])
                self.assertEqual([body[1] for body in packets].count(0x87), int(lucky))
                self.assertFalse(any(body[1] == 0xBF for body in packets))
                self.assertEqual(combat.crystals[48].health, 7 if lucky else 0)
                self.assertEqual([call.args[3] for call in combat.physical_noncritical.call_args_list],
                                 [30, 50] if lucky else [30, 50, 100])
                self.assertIsNone(actor.trial_repeat)

    def test_sword_jump_moves_projectile_to_later_step_without_delaying_the_sword_gain(self):
        skill = TrialSkill(5, 2, 1, 13, 8, 0, 0.76, 1.12, 0.3, alternate_release_delay=1.2,
                           jump_chance=2, jump_method=0x84, jump_delay=0.76, physical_percent=85)
        packet = struct.pack("<BBHHHBIHffQ", 0x71, 0x88, 75, 3007, 48, 0x84, 88, 90, 1, 1, 16)
        combat = SimpleNamespace(
            skills={3007: skill}, crystals={48: Crystal((1, 0, 1), 16, 11)},
            cast_method_jump=Mock(return_value=True),
            action_packets=Mock(return_value=(b"", packet)),
            pay_cost=Mock(return_value=(b"new-save", bytes.fromhex("71b6080034000000"))),
            travel_delay=Mock(return_value=0.2),
        )
        world = SimpleNamespace(trial_combat=combat, player_auto_ids={1: 75})
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True)
        self.addCleanup(srv.stop)
        actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        actor.senders = {0: nt.SafeSender(1)}
        actor.action_seed = 69
        actor.pending_trial_cast = TrialCast(48, 3007, 10, 10, 10.76, 11.12, b"", b"",
                                            announced=True, started=True)
        srv.online_by_char_name[actor.character_name] = actor
        srv._queue_world_preview = Mock()
        srv._checkpoint_trial_save = Mock()
        srv._advance_trial_cast(actor, combat, 10.76)
        combat.cast_method_jump.assert_called_once_with(69, 2)
        srv._checkpoint_trial_save.assert_called_once_with(actor, b"new-save")
        self.assertEqual(srv._queue_world_preview.call_args.args, (actor, packet))
        srv._advance_trial_cast(actor, combat, 11.121)
        self.assertFalse(actor.trial_impacts)
        srv._poll_sword_states()
        self.assertEqual(srv._queue_world_preview.call_args.args[1],
                         bytes.fromhex("718f4b000040000100") + bytes(8) + b"\xff" * 4 + bytes(4))
        srv._advance_trial_cast(actor, combat, 11.201)
        self.assertEqual(actor.sword_state, (64, 1))
        self.assertAlmostEqual(actor.trial_impacts[0].at, 11.401)
        for _ in range(3):
            srv._gain_sword(actor)
            srv._poll_sword_states()
        self.assertEqual(actor.sword_state, (66, 4))
        deleted, refreshed = [call.args[1] for call in srv._queue_world_preview.call_args_list[-2:]]
        self.assertEqual(deleted, bytes.fromhex("718f4b000142000300"))
        self.assertEqual(refreshed[:9], bytes.fromhex("718f4b000042000400"))

    def test_opening_motion_finishes_with_the_item_and_movement_cancels_before_save(self):
        worker = Mock()
        worker.expression_viewers.return_value = frozenset((1,))
        worker.move.return_value = PositionCheckpoint(1, 1, (1, 0, 0))
        item_use = Mock()
        item_use.begin.return_value = PendingItemUse(1, 11829, 33, 50, False, 500, 7)
        world = SimpleNamespace(item_use=item_use, player_auto_ids={1: 75},
                                preview_navigation_id=lambda _: 16, move_position=lambda _, xyz: xyz,
                                update_member=Mock())
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        actor.original_client = actor.in_world = True
        actor.rust_position = PositionCheckpoint(1, 0, (0, 0, 0))
        actor.saved_entry_blob = encode_player_save()
        actor.senders = {0: nt.SafeSender(1)}
        srv.online_by_char_name[actor.character_name] = actor
        srv._queue_world_preview = Mock()
        request = bytes.fromhex("290bcb000000000000")
        start = bytes.fromhex("71884b00070000000078563412000000000000000000001000000000000000")
        stop = bytes.fromhex("71874b000000000000785634120000")
        with patch("native_gateway_server.secrets.randbits", return_value=0x12345678):
            with patch("native_gateway_server.time.monotonic", return_value=10):
                srv._dispatch_world(actor, request)
            self.assertEqual([call.args[1] for call in srv._queue_world_preview.call_args_list], [
                bytes.fromhex("71cb0321003200"), bytes.fromhex("71cc0bcb00ff"), start,
            ])
            srv._queue_world_preview.reset_mock()
            with patch("native_gateway_server.time.monotonic", return_value=11):
                srv._dispatch_world(actor, nt.encode_world_move(1, 0, 0, 16))
                srv._poll_item_uses()
            item_use.finish.assert_not_called()
            self.assertEqual([call.args[1] for call in srv._queue_world_preview.call_args_list], [
                bytes.fromhex("71cb0321000200"), bytes.fromhex("71ba00d700") + bytes(56), stop,
            ])
            srv._queue_world_preview.reset_mock()
            item_use.finish.return_value = (actor.saved_entry_blob, [bytes.fromhex("71b62900f4010000")])
            with patch.object(srv.control_plane, "write_v11_save") as write:
                with patch("native_gateway_server.time.monotonic", return_value=12):
                    srv._dispatch_world(actor, request)
                with patch("native_gateway_server.time.monotonic", return_value=14):
                    srv._poll_item_uses()
                    srv._poll_item_uses()
                write.assert_called_once()
            frames = [call.args[1] for call in srv._queue_world_preview.call_args_list]
            self.assertEqual(frames[3:5], [bytes.fromhex("71b62900f4010000"), bytes.fromhex("71cb0321000100")])
            self.assertEqual(frames[-1][:13], stop[:13])

    def test_a_committed_impact_enters_fight_and_pauses_dance_until_actions_finish(self):
        worker = Mock()
        worker.settle_fight.return_value = False
        world = SimpleNamespace(player_auto_ids={1: 75, 2: 76})
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        actor, observer = [GatewayPeerSession(("127.0.0.1", i), 1, i, "test", i, i, str(i), b"", 133, 1)
                           for i in (1, 2)]
        for peer in (actor, observer):
            peer.senders = {0: nt.SafeSender(1)}
            srv.online_by_char_name[peer.character_name] = peer
        observer.preview_visible = {75: "player", 46: "npc"}
        actor.rust_position = PositionCheckpoint(1, 0, (0, 0, 0))
        actor.saved_entry_blob = encode_player_save()
        actor.idle_movement = (350, 350, 353, 353, 10)
        crystal = Crystal((1, 0, 1), 1, 11)
        damage_packet = bytes.fromhex("71912e000b00000005")
        combat = SimpleNamespace(crystals={46: crystal}, hit=Mock(
            return_value=(actor.saved_entry_blob, 0, [damage_packet], [], False)))
        srv._queue_world_preview = Mock()
        actor.pending_trial_cast = Mock()
        self.assertTrue(srv._resolve_trial_impact(actor, combat, TrialImpact(100, 46, 4001, 0), 100))
        worker.fight_hit.assert_called_once_with(1, actor.rust_position, 46, 0, False)
        self.assertTrue(actor.in_fight)
        self.assertEqual([call.args for call in srv._queue_world_preview.call_args_list],
                         [(actor, bytes.fromhex("71854b00010100") + bytes(12)),
                          (observer, bytes.fromhex("71854b00010100") + bytes(12)),
                          (actor, damage_packet), (observer, damage_packet)])
        srv._poll_idle_movements()
        self.assertEqual(srv._queue_world_preview.call_args.args, (observer, bytes.fromhex("71854b0020") + bytes(14)))
        with patch("native_gateway_server.time.monotonic", return_value=101):
            srv._poll_fight_status()
            worker.settle_fight.assert_not_called()
            actor.pending_trial_cast = None
            srv._poll_fight_status()
        self.assertFalse(actor.in_fight)
        self.assertEqual(srv._queue_world_preview.call_args.args,
                         (observer, bytes.fromhex("71854b00010000") + bytes(12)))
        srv._poll_idle_movements()
        self.assertEqual(srv._queue_world_preview.call_args.args,
                         (observer, bytes.fromhex("719e4b005e015e01610161010a00")))

    def test_skill_emote_naturally_expires_and_movement_interrupts_only_the_active_action(self):
        world = SimpleNamespace(idle_actions={}, social_actions={15: (0, 34, 56, 10)},
                                player_auto_ids={1: 75}, trial_combat=None, item_use=None, entry_script=None,
                                social_target=lambda _, peer: (75, peer.position_xyz, 0x3456, None),
                                move_position=lambda _, xyz: xyz, update_member=Mock())
        worker = Mock()
        worker.expression_viewers.return_value = frozenset((1,))
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        actor.original_client = actor.in_world = True
        actor.rust_position = PositionCheckpoint(1, 0, (1, 2, 3))
        actor.position_xyz = (1, 2, 3)
        actor.yaw = 20
        actor.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 1, 7: 100})
        actor.senders = {0: nt.SafeSender(1)}
        srv.online_by_char_name[actor.character_name] = actor
        srv._queue_world_preview = Mock()
        request = bytes.fromhex("48020f0000000000")
        start = bytes.fromhex("71884b0022004b00007856341214000000803f000040405634000000000000")
        stop = bytes.fromhex("71874b000000000000785634121400")
        with patch("native_gateway_server.secrets.randbits", return_value=0x12345678):
            with patch("native_gateway_server.time.monotonic", return_value=10):
                srv._dispatch_world(actor, request)
                srv._dispatch_world(actor, request)
            srv._queue_world_preview.assert_called_once_with(actor, start)
            with patch("native_gateway_server.time.monotonic", return_value=12.24):
                srv.poll_once(timeout=0)
                self.assertIsNone(actor.social_action)
                srv._dispatch_world(actor, request)
            worker.move.return_value = PositionCheckpoint(1, 1, (4, 2, 3))
            with patch("native_gateway_server.time.monotonic", return_value=12.5):
                srv._dispatch_world(actor, nt.encode_world_move(4, 2, 3, 17))
            self.assertIsNone(actor.social_action)
            self.assertEqual(actor.moves_applied, 1)
            self.assertEqual([call.args for call in srv._queue_world_preview.call_args_list],
                             [(actor, start), (actor, start), (actor, stop)])

    def test_learned_idle_action_projects_to_visible_rust_recipients_and_toggles_off(self):
        params = (350, 350, 353, 353, 10)
        world = SimpleNamespace(idle_actions={19: (128, params)}, player_auto_ids={1: 75, 2: 76, 3: 77})
        worker = Mock()
        worker.expression_viewers.return_value = frozenset((1, 2))
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        peers = [GatewayPeerSession(("127.0.0.1", i), 1, i, "pilot", 1, i, str(i), b"", 133, 1)
                 for i in range(1, 4)]
        for peer in peers:
            peer.original_client = peer.in_world = True
            peer.senders = {0: nt.SafeSender(1)}
            peer.preview_visible = {75: "player"}
            srv.online_by_char_name[peer.character_name] = peer
        actor, observer, _ = peers
        actor.rust_position = PositionCheckpoint(1, 0, (0, 0, 0))
        actor.saved_entry_blob = update_player_attributes(encode_player_save(), {7: 100})
        srv._queue_world_preview = Mock()
        request = bytes.fromhex("4802130000000000")
        srv._dispatch_world(actor, request)
        worker.expression_viewers.assert_not_called()
        actor.saved_entry_blob = update_player_bit_flags(actor.saved_entry_blob, {128: True})
        srv._dispatch_world(actor, request)
        worker.expression_viewers.assert_called_once_with(1, actor.rust_position, 19)
        observer.senders[0].next_sequence = observer.senders[0].window
        srv._poll_idle_movements()
        start = bytes.fromhex("719e4b005e015e01610161010a00")
        srv._queue_world_preview.assert_called_once_with(actor, start)
        self.assertEqual(observer.pending_idle_movements, {75: params})
        observer.senders[0].next_sequence = 0
        srv._poll_idle_movements()
        self.assertEqual(srv._queue_world_preview.call_args_list[-1].args, (observer, start))
        srv._queue_world_preview.reset_mock()
        srv._dispatch_world(actor, request)
        srv._poll_idle_movements()
        self.assertIsNone(actor.idle_movement)
        clear = bytes.fromhex("71854b0020") + bytes(14)
        self.assertEqual([call.args for call in srv._queue_world_preview.call_args_list],
                         [(actor, clear), (observer, clear)])

    def test_native_cast_reports_missing_group_and_busy_action_to_the_caster(self):
        skill = TrialSkill(7.5, 20, 1, 5, 0, 2, 0, 0.6, 0.3)
        world = SimpleNamespace(player_auto_ids={1: 75}, trial_combat=SimpleNamespace(skills={4001: skill}))
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True)
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.original_client = peer.in_world = True
        peer.saved_entry_blob = encode_player_save()
        peer.senders = {0: nt.SafeSender(1)}
        srv._queue_world_preview = Mock()
        for skill_id, reason in ((3001, 0x94), (4001, 0x29)):
            with self.subTest(skill=skill_id):
                if reason == 0x29:
                    peer.pending_item_use = (1, Mock())
                request = struct.pack("<BBHH22xfffQI", 0x4A, 2, skill_id, 46, 0, 0, 0, 1, 0)
                srv._dispatch_world(peer, request)
                response = struct.pack("<BBBH", 0x71, 0xBA, 0, reason) + bytes(56)
                srv._queue_world_preview.assert_called_with(peer, response)
                self.assertIsNone(peer.pending_trial_cast)
        peer.pending_item_use = None
        peer.preview_visible[46] = "npc"
        peer.saved_entry_blob, _ = grant_player_skills(peer.saved_entry_blob, [3001])
        request = struct.pack("<BBHH22xfffQI", 0x4A, 2, 3001, 46, 0, 0, 0, 1, 0)
        srv._queue_world_preview.reset_mock()
        srv._dispatch_world(peer, request)
        reject = bytes.fromhex("71ba009300") + bytes(56)
        clear = bytes.fromhex("71874b00") + bytes(11)
        self.assertEqual([call.args for call in srv._queue_world_preview.call_args_list],
                         [(peer, reject), (peer, clear)])
        srv._queue_world_preview.reset_mock()
        peer.pending_item_use = (1, Mock())
        srv._dispatch_world(peer, request)
        srv._queue_world_preview.assert_called_once_with(peer, reject)

    def test_line_observations_keep_bounded_shape_and_redacted_protocol_events(self):
        observations = LineObservations()
        line = GatewayLineServer(("127.0.0.1", 15068), Mock(), observations)
        address = ("127.0.0.1", 40000)
        for _ in range(32):
            observations.received(b"\x00\x01test")
        data = b"\x01"
        observations.received(data)
        self.assertEqual(line.feed(data, address), [])
        line._note(address, f"REBIND_ADOPT from {address}")
        observations.sent()
        snapshot = observations.snapshot()
        self.assertEqual((snapshot["datagrams_in"], snapshot["datagrams_out"]), (33, 1))
        self.assertEqual(snapshot["events"], {"DROP_BAD_CHECKSUM": 1, "REBIND_ADOPT": 1})
        self.assertEqual(len(snapshot["recent_datagrams"]), 32)
        self.assertEqual(snapshot["recent_datagrams"][0], {"sequence": 2, "kind": 1, "length": 6})
        self.assertEqual(snapshot["recent_datagrams"][-1], {"sequence": 33, "kind": None, "length": 1})
        self.assertNotIn("40000", str(snapshot))

    def test_manual_capture_records_only_selected_world_action_bodies(self):
        srv = NativeGatewayServer(capture_world_actions=True)
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.original_client = True
        srv.sessions_by_addr[peer.addr] = peer
        srv._dispatch_world(peer, b"\x47\x06")
        peer.in_world = True
        srv._dispatch_world(peer, b"\x47\x06")
        srv._dispatch_world(peer, b"\x48\x00" + bytes(6))
        srv._dispatch_world(peer, b"\x48\x0e" + bytes(6))
        srv._dispatch_world(peer, b"\x48\x02" + bytes(6))
        srv._dispatch_world(peer, b"\xffprivate")
        trace = srv.snapshot()["sessions"][0]["recent_world_requests"]
        self.assertEqual(trace, [
            {"sequence": 1, "opcode": 0x47, "variant": None, "length": 2, "body_hex": "4706"},
            {"sequence": 3, "opcode": 0x48, "variant": 0x0E, "length": 8},
            {"sequence": 4, "opcode": 0x48, "variant": 2, "length": 8, "body_hex": "4802000000000000"},
            {"sequence": 5, "opcode": 0xFF, "variant": None, "length": 8},
        ])

    def test_rust_position_rejection_never_falls_back_to_the_legacy_position(self):
        world = Mock()
        world.move_position.return_value = (2, 3, 4)
        worker = Mock()
        worker.move.side_effect = PositionWorkerError("worker closed")
        worker.leave.side_effect = PositionWorkerError("world:StaleSession")
        srv = NativeGatewayServer(world_scene=world, preview_world_entry=True, position_worker=worker)
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.original_client = peer.in_world = True
        peer.position_xyz = [1, 3, 4]
        peer.rust_position = PositionCheckpoint(1, 0, (1, 3, 4))
        srv.online_by_char_name[peer.character_name] = peer
        srv._dispatch_world(peer, nt.encode_world_move(2, 3, 4, 1))
        self.assertEqual(peer.position_xyz, [1, 3, 4])
        self.assertEqual(peer.moves_applied, 0)
        world.update_member.assert_not_called()
        with patch.object(srv.control_plane, "route_and_dispatch") as legacy:
            srv._persist_session_leave(peer, opcode=RETURN_CHAR_SELECT_OPCODE)
            legacy.assert_not_called()
        self.assertFalse(peer.in_world)
        self.assertEqual(srv.stats["rust_position_rejections"], 2)

    def test_world_request_trace_is_bounded_and_contains_only_packet_shape(self):
        srv = NativeGatewayServer()
        self.addCleanup(srv.stop)
        peer = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        peer.original_client = True
        srv.sessions_by_addr[peer.addr] = peer
        srv._dispatch_world(peer, b"\x29\xff")
        self.assertEqual(srv.snapshot()["sessions"][0]["recent_world_requests"], [])

        peer.in_world = True
        for variant in range(32, 65):
            srv._dispatch_world(peer, bytes((0x29, variant)) + b"example payload")
        srv._dispatch_world(peer, b"\xff\x00")
        trace = srv.snapshot()["sessions"][0]["recent_world_requests"]
        self.assertEqual(len(trace), 32)
        self.assertEqual(trace[0], {"opcode": 0x29, "variant": 34, "length": 17})
        self.assertEqual(trace[-1], {"opcode": 0xFF, "variant": None, "length": 2})

    def test_departing_drop_owner_releases_only_their_uncollected_loot(self):
        combat = TrialCombat.__new__(TrialCombat)
        own = Crystal((0, 0, 0), 1, 11, owner=1, respawn_seconds=10)
        other = Crystal((0, 0, 0), 1, 11, owner=2, respawn_seconds=10)
        collected = Crystal((0, 0, 0), 1, 11, owner=1, looted=True,
                            respawn_seconds=10, remove_at=105)
        own.die(99, 1)
        other.die(99, 2)
        collected.health = 0
        combat.crystals = {76: own, 77: other, 78: collected}
        objects = SimpleNamespace(objects={k: {"object_id": k, "position_xz": (k, 0), "ground_height": 0,
                                                "navigation_id": "0x1"} for k in combat.crystals})
        world = GatewayScene(SimpleNamespace(), {}, objects, 1, trial_combat=combat)
        world._ground_segment = lambda start, end: (end, 1)
        for target, crystal in combat.crystals.items():
            world.schedule_respawn(target, crystal, 99)
        srv = NativeGatewayServer(world_scene=world)
        self.addCleanup(srv.stop)
        owner = SimpleNamespace(character_id=1, client_id=4)
        world.update_member(owner, (0, 0, 0))
        stale = SimpleNamespace(character_id=1, client_id=3)

        with patch("gateway_scene.time.monotonic", return_value=100):
            world.leave(stale)
            self.assertEqual((own.owner, own.remove_at), (1, 699))
            world.leave(owner)
        self.assertEqual((own.owner, own.remove_at), (None, 105))
        self.assertEqual((other.owner, other.remove_at), (2, 699))
        self.assertEqual(collected.remove_at, 105)

        with patch("native_gateway_server.time.monotonic", return_value=105):
            srv._poll_trial_casts()
        self.assertEqual(set(combat.crystals), {77})
        self.assertEqual(len(world.pending_respawns), 3)
        with patch("native_gateway_server.time.monotonic", return_value=109):
            srv._poll_trial_casts()
        self.assertEqual(set(combat.crystals), {77, 80, 81, 82})
        self.assertEqual((other.owner, other.health, other.generation), (2, 0, 0))
        for target in (80, 81, 82):
            live = combat.crystals[target]
            self.assertEqual((live.health, live.generation, live.owner, live.looted), (11, 1, None, False))
        self.assertFalse(world.pending_respawns)
        self.assertEqual(combat.crystals[81].position, (77.75, 0, 0.25))
        with patch("native_gateway_server.time.monotonic", return_value=699):
            srv._poll_trial_casts()
        self.assertEqual(set(combat.crystals), {80, 81, 82})
        self.assertEqual(set(world.refresh_objects), {80, 81, 82})

    def test_trial_repeat_can_start_before_previous_hit_and_move_cancels_only_repeat(self):
        combat = TrialCombat.__new__(TrialCombat)
        combat.skills = {4007: TrialSkill(7.5, 8706, 1, 5, 0, 2, 0, 0.6, 0.3, 1.12)}
        combat.crystals = {76: Crystal((6.6, 0, 0), 1, 11)}
        combat.character_size = lambda template: 0
        combat.can_cast = lambda save, skill, states=(), *, ride=None: True
        scene = SimpleNamespace(trial_combat=combat, player_auto_ids={1: 75}, preview_navigation_id=lambda xyz: 1)
        srv = NativeGatewayServer(world_scene=scene, preview_world_entry=True)
        self.addCleanup(srv.stop)

        def player(char_id, visible):
            session = GatewayPeerSession(("127.0.0.1", char_id), 1, char_id, "pilot",
                                         1, char_id, str(char_id), b"", 133, 1)
            session.preview_visible = visible
            session.senders = {0: nt.SafeSender(1)}
            return session

        caster, observer, far = player(1, {76: "npc"}), player(2, {76: "npc"}), player(3, {})
        caster.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57})
        srv.online_by_char_name = {"caster": caster, "observer": observer, "far": far}
        sent = []
        srv._queue_world_preview = lambda peer, body: sent.append((peer.character_id, body))

        def poll(at):
            with patch("native_gateway_server.time.monotonic", return_value=at):
                srv._poll_trial_casts()

        self.assertTrue(srv._begin_trial_cast(caster, {"skill_id": 4007, "target_id": 76}, 100))
        for at in (100.04, 100.081, 100.69, 101.22, 101.27):
            poll(at)
        self.assertEqual([body[1] for _, body in sent].count(0x88), 2)
        self.assertEqual([body[1] for _, body in sent].count(0x81), 1)
        self.assertEqual(combat.crystals[76].health, 11)
        repeat = sent[-1][1]
        caster.position_xyz = (18, 0, 0)
        srv._interrupt_trial_cast(caster)
        self.assertEqual(sent[-1][1], bytes.fromhex("71874b000000000000") + repeat[9:15])
        observer.senders[0].next_sequence = observer.senders[0].window
        caster.senders[0].next_sequence = caster.senders[0].window
        poll(101.7)
        self.assertEqual(combat.crystals[76].health, 11)
        self.assertEqual(len(caster.trial_impacts), 1)
        caster.senders[0].next_sequence = 0
        poll(101.71)
        self.assertEqual(combat.crystals[76].health, 6)
        self.assertEqual(caster.trial_impacts, [])
        self.assertEqual([peer for peer, body in sent if body[1] == 0x91], [1])
        self.assertEqual(set(observer.pending_npc_hits), {76})
        observer.senders[0].next_sequence = 0
        poll(103)
        self.assertFalse(observer.pending_npc_hits)
        self.assertEqual(combat.crystals[76].health, 6)
        self.assertEqual([peer for peer, body in sent if body[1] == 0x91], [1, 2])
        self.assertEqual(caster.trial_impacts, [])

    def test_trial_movement_cancels_before_release_and_preserves_released_hit(self):
        for move_at, expected_health in ((101.7, 11), (102.1, 0)):
            with self.subTest(move_at=move_at):
                combat = TrialCombat.__new__(TrialCombat)
                combat.critical_draw = lambda limit: limit - 1
                combat.skills = {4001: TrialSkill(9, 20, 1, 22, 13, 0, 1.44, 1.96, 0.3)}
                combat.crystals = {76: Crystal((6, 0, 0), 1, 11)}
                combat.character_size = lambda template: 0
                combat.can_cast = lambda save, skill, states=(), *, ride=None: read_player_attributes(save)[8] >= 13
                scene = SimpleNamespace(trial_combat=combat, player_auto_ids={1: 75},
                                        preview_navigation_id=lambda xyz: 1)
                srv = NativeGatewayServer(world_scene=scene, preview_world_entry=True)
                self.addCleanup(srv.stop)
                session = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
                session.preview_visible = {76: "npc"}
                session.senders = {0: nt.SafeSender(1)}
                session.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57, 8: 170})
                srv.online_by_char_name = {"pilot": session}
                srv._checkpoint_trial_save = lambda peer, save: setattr(peer, "saved_entry_blob", save)
                sent = []
                srv._queue_world_preview = lambda peer, body: sent.append(body[1])

                task = {"skill_id": 4001, "target_id": 76}
                self.assertTrue(srv._begin_trial_cast(session, task, 100.0))
                self.assertEqual(sent, [0x81])
                with patch("native_gateway_server.time.monotonic", return_value=100.04):
                    srv._poll_trial_casts()
                self.assertEqual(sent, [0x81, 0x83, 0xBF, 0x88])
                with patch("native_gateway_server.time.monotonic", return_value=101.49):
                    srv._poll_trial_casts()
                self.assertEqual(read_player_attributes(session.saved_entry_blob)[8], 157)
                self.assertEqual(combat.crystals[76].health, 11)
                with patch("native_gateway_server.time.monotonic", return_value=move_at):
                    srv._poll_trial_casts()
                session.position_xyz = (18, 0, 0)
                srv._interrupt_trial_cast(session)
                with patch("native_gateway_server.time.monotonic", return_value=103):
                    srv._poll_trial_casts()
                self.assertEqual(combat.crystals[76].health, expected_health)
                self.assertEqual(sent.count(0x91), int(expected_health == 0))

    def test_avatar_toggle_updates_wearer_and_players_who_see_them(self):
        def peer(character_id, visible):
            return GatewayPeerSession(("127.0.0.1", character_id), 1, character_id, "pilot",
                                      1, character_id, str(character_id), b"", 133, 1,
                                      in_world=True, original_client=True, preview_visible=visible,
                                      senders={0: nt.SafeSender(0)})

        wearer, observer, far = peer(1, {}), peer(2, {75: "player"}), peer(3, {})
        wearer.scene_id, wearer.gzs_index, wearer.position_xyz = 133, 1, (0, 0, 0)
        wearer.appearance = (57, 1, 6)
        wearer.visible_equipment = (925,) + (0,) * 7
        unit = bytearray(140)
        struct.pack_into("<HQH", unit, 2, 13380, 1, 1815)
        save = seed_player_inventory(encode_player_save(), [bytes(unit)], {9: 22})
        wearer.saved_entry_blob = update_player_bit_flags(save, {298: True, 299: True})
        model = SimpleNamespace(cells=("", "", "0"))
        item = SimpleNamespace(cells=("", "", "", "", "", "925"))
        rows = {141: {57: model}, 41: {13380: item}}
        tables = SimpleNamespace(manager=SimpleNamespace(table=lambda kind: SimpleNamespace(row=rows[kind].__getitem__)))
        scene = SimpleNamespace(starter_tables=tables, player_auto_ids={1: 75})
        srv = NativeGatewayServer(world_scene=scene, preview_world_entry=True)
        self.addCleanup(srv.stop)
        srv.online_by_char_name = {"wearer": wearer, "observer": observer, "far": far}
        sent = []
        srv._queue_world_preview = lambda peer, body: sent.append((peer.character_id, body))

        srv._dispatch_world(wearer, struct.pack("<BBHHHB", 0x29, 0x2C, 1816, 298, 0, 0))
        self.assertEqual(sent, [])
        self.assertIsNone(srv.control_plane.read_v11_save("1"))
        srv._dispatch_world(wearer, struct.pack("<BBHHHB", 0x29, 0x2C, 1815, 298, 0, 0))
        self.assertEqual(sent, [(1, bytes.fromhex("71b7052a0100")),
                                (1, bytes.fromhex("71894b00000000")),
                                (2, bytes.fromhex("71894b00000000"))])
        self.assertEqual(wearer.visible_equipment, (0,) * 8)
        self.assertEqual(read_player_bit_flags(srv.control_plane.read_v11_save("1")), {299})

    def test_incompatible_original_client_line_port(self):
        from start_field_practice import prepare_run
        for port in (13182, 13186, -4, 65536):
            with self.assertRaises(ValueError):
                prepare_run(None, 3, port, 60)
            with self.assertRaises(ValueError):
                with listen_for_line(("127.0.0.1", 13184), None, port):
                    self.fail("unexpected line listener")

    def test_returning_to_line_allocates_a_new_ticket_for_the_same_character(self):
        srv = NativeGatewayServer().start()
        try:
            def allocate_route():
                return srv.provision_route(account="pilot", account_id=88, character_id=91,
                                           character_name="pilot", route_password=0)

            ids = []
            with listen_for_line(srv.address, allocate_route, 0) as line_address:
                self.assertEqual(line_address[1] % 4, 0)
                for _ in range(2):
                    route = read_test_ticket(line_address)
                    ids.append(route["client_id"])
                    with NativeGatewayClient(srv.address) as client:
                        client.handshake(route["client_id"], route["token"])
                        self.assertEqual(client.gms_login("pilot", "pw")["result_code"], 1)
                        self.assertEqual(client.gms_query_character_info()["character_id"], 91)
                        client.close()
            self.assertNotEqual(ids[0], ids[1])
        finally:
            srv.stop()

    def test_original_client_login_first_keeps_account_password_check(self):
        srv = NativeGatewayServer(client_lobby=True).start()
        try:
            account = "gwbot1"
            route = srv.provision_route(account=account, account_id=88, character_id=91, character_name="pilot")
            private_key, public_key = nt.generate_dh_keypair()
            hello = nt.encode_hello(public_key, route["client_id"], route["route_password"])
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                peer.settimeout(2)
                peer.connect(srv.address)
                peer.send(nt.seal_frame(b"\x81" + hello[2:]))
                challenge = nt.decode_challenge(peer.recv(4096))
                slot = challenge["server_slot"]
                key = nt.derive_shared_key(private_key, challenge["server_pub128"])
                tx = nt.NativeQuickCrypt(key)
                rx = nt.NativeQuickCrypt(key)
                sender = nt.SafeSender(slot, channel=0)
                receiver = nt.SafeReceiver(0)

                fixture_digest = hashlib.md5(b"pw", usedforsecurity=False).hexdigest()
                wrong_digest = hashlib.md5(b"wrong", usedforsecurity=False).hexdigest()
                for password, status in (("pw", 2), (wrong_digest, 2), (fixture_digest, 1)):
                    body = nt.encode_gms_login_req(account, password, user_info="ui-data")
                    length_offset = 2 + len(account)
                    _, fields_offset = nt.decode_vn2(body, length_offset)
                    extension = b"\x20\x02\x00\x23\x04\x20abcdefgh\x21"
                    fields = body[fields_offset:-1].replace(b"ui-data", b"\x98i-data") + extension
                    native_body = body[:length_offset] + nt.encode_vn2(len(fields)) + fields
                    login = nt.wrap_client_route(nt.ROUTE_GMS, native_body)
                    frame, = sender.queue(login, lambda data: tx.transform(data, decrypt=False))
                    peer.send(frame)
                    self.assertEqual(nt.open_frame(peer.recv(4096))[0], nt.FRAME_ACK5)
                    reply, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                    self.assertEqual(nt.decode_gms_login_reply(reply)["result_code"], status)
                    peer.send(nt.encode_ack5(slot, {0: receiver.build_ack()}))
                    snapshot = srv.snapshot()
                    self.assertEqual(snapshot["sessions"][0]["logged_in"], status == 1)
                    self.assertEqual(snapshot["last_fixture_credential_check"], {
                        "account_matches": True,
                        "password_bytes": len(password),
                        "plain_matches": password == "pw",
                        "md5_hex_matches": password == fixture_digest,
                    })
                self.assertEqual(srv.snapshot()["stats"]["handshakes_ok"], 1)
                self.assertEqual(srv.snapshot()["login_outcomes"], {"credentials": 2, "accepted": 1})

                name = "一个蘑菇"
                raw_name = name.encode("gbk")
                request = b"\x04\x03" + bytes([len(raw_name)]) + raw_name + struct.pack("<BHHB", 3, 4, 0, 1)
                frame, = sender.queue(nt.wrap_client_route(nt.ROUTE_GMS, request),
                                      lambda data: tx.transform(data, decrypt=False))
                peer.send(frame)
                self.assertEqual(nt.open_frame(peer.recv(4096))[0], nt.FRAME_ACK5)
                create, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                record, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                self.assertEqual(create, b"\x70\x04\x03\x00")
                self.assertEqual(record[:12], b"\x70\x04\x00\x00" + struct.pack("<Q", 91))
                disk_record = srv.control_plane.read_v11_save("91")
                self.assertIn(b"\x20\x0a\x00\x23\x04\x81\x01", record)
                utf8_name = name.encode("utf-8")
                self.assertIn(b"\x01\x07\x00" + nt.encode_vn2(len(utf8_name)) + utf8_name, record)
                self.assertIn(raw_name, disk_record)
                self.assertEqual(decode_player_save(record[12:] + b"\xff")["safe_atbs"],
                                 decode_player_save(disk_record)["safe_atbs"])
                saved = decode_player_save(disk_record, include_character_name=True)
                self.assertEqual(saved["identity"], {"only_id": 91, "account_id": 88})
                self.assertEqual(saved["safe_fields"]["character_name"], name)
                self.assertEqual((saved["safe_atbs"]["0"], saved["safe_atbs"]["42"]), (4, 3))
                peer.send(nt.encode_ack5(slot, {0: receiver.build_ack()}))

                query = nt.wrap_client_route(nt.ROUTE_GMS, nt.encode_gms_charinfo_req())
                frame, = sender.queue(query, lambda data: tx.transform(data, decrypt=False))
                peer.send(frame)
                self.assertEqual(nt.open_frame(peer.recv(4096))[0], nt.FRAME_ACK5)
                listed, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                completed, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                self.assertEqual(listed, record)
                self.assertEqual(nt.decode_gms_charinfo_reply(completed), {"result_code": 0, "character_id": 91})
                peer.send(nt.encode_ack5(slot, {0: receiver.build_ack()}))

                def exchange(body):
                    frame, = sender.queue(nt.wrap_client_route(nt.ROUTE_GMS, body), tx.transform)
                    peer.send(frame)
                    self.assertEqual(nt.open_frame(peer.recv(4096))[0], nt.FRAME_ACK5)
                    result, = receiver.feed(peer.recv(4096), lambda data: rx.transform(data, decrypt=True))
                    peer.send(nt.encode_ack5(slot, {0: receiver.build_ack()}))
                    return result

                ticket = nt.decode_gms_start_verify(exchange(b"\x18"))
                self.assertEqual(ticket["kind"], 7)
                reply = exchange(nt.encode_gms_select_char_req(91))
                self.assertEqual(nt.decode_gms_select_char_reply(reply), {"result_code": 0, "character_id": 91})
                self.assertEqual(srv.snapshot()["sessions"][0]["selected_character_id"], 91)
                self.assertEqual(exchange(b"\x08\x09"), b"\x70\x08\x00")
                confirm = nt.encode_gms_confirm_start_req(ticket["transaction_id"])
                self.assertFalse(nt.decode_gms_start_result(exchange(confirm))["success"])
                self.assertEqual(exchange(b"\x08\x01\x00\x00\x00"), b"\x70\x08\x01")
                self.assertEqual(srv.snapshot()["sessions"][0]["line_selection_request"], (5, 1))
                success = exchange(confirm)
                self.assertEqual(success, bytes.fromhex("700524000000000001000001"))
                self.assertTrue(nt.decode_gms_start_result(success)["success"])
                self.assertTrue(srv.snapshot()["sessions"][0]["in_world"])
        finally:
            srv.stop()

    def test_pending_native_hello_reuses_challenge_and_waits_for_proof(self):
        srv = NativeGatewayServer().start()
        try:
            route = srv.provision_route(account="pilot", account_id=88, character_id=91, character_name="pilot")
            private_key, public_key = nt.generate_dh_keypair()
            hello = nt.encode_hello(public_key, route["client_id"], route["route_password"])
            native_hello = nt.seal_frame(b"\x81" + hello[2:])
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                peer.settimeout(2)
                peer.connect(srv.address)
                peer.send(native_hello)
                raw_challenge = peer.recv(4096)
                challenge = nt.decode_challenge(raw_challenge)
                slot = challenge["server_slot"]
                self.assertGreater(slot, 0)
                self.assertEqual(raw_challenge[4:6], slot.to_bytes(2, "little"))

                peer.send(native_hello)
                self.assertEqual(peer.recv(4096), raw_challenge)
                self.assertEqual(srv.snapshot()["handshake_rejections"], {})

                shared_key = nt.derive_shared_key(private_key, challenge["server_pub128"])
                cipher = nt.NativeQuickCrypt(shared_key)
                sender = nt.SafeSender(slot, channel=0)
                early_data, = sender.queue(b"\x66\x1e", lambda data: cipher.transform(data, decrypt=False))
                peer.send(early_data)
                peer.send(nt.encode_proof(shared_key, 1, peer_slot=slot))
                nt.decode_proof_ack(peer.recv(4096))

                snapshot = srv.snapshot()
                self.assertEqual(snapshot["preproof_frame_kinds"], {nt.FRAME_DATA: 1})
                self.assertTrue(snapshot["sessions"][0]["handshake_complete"])
                self.assertFalse(snapshot["sessions"][0]["logged_in"])
        finally:
            srv.stop()

    def test_native_movement_uses_mesh_height_when_move_has_no_height(self):
        path = "area/030c7.dnm"
        mesh = {"vertices": [(0, 348, 0), (0, 349, 4), (4, 348, 0)],
                "faces": [(0, 1, 2)], "links": []}
        navigation = SimpleNamespace(requests=[path], components={path: mesh})
        scene = SimpleNamespace(entry=SimpleNamespace(scene_id=133), navigation=navigation)
        world = GatewayScene(scene, {"instance_id": 1, "area_list_ids": []}, SimpleNamespace(objects={}), 1)
        session = SimpleNamespace(scene_id=133, gzs_index=1, position_xyz=[1, 348.25, 1])

        self.assertEqual(world.move_position(session, (1.5, 0, 1.5)), [1.5, 348.375, 1.5])
        self.assertEqual(world.move_position(session, (1.5, 348.4, 1.5)), [1.5, 348.375, 1.5])

    def test_constructed_world_refuses_foreign_save_even_with_fallback(self):
        scene = SimpleNamespace(entry=SimpleNamespace(scene_id=80))
        world = GatewayScene(scene, {"instance_id": 1, "area_list_ids": [980]}, SimpleNamespace(objects={}), 1)
        srv = NativeGatewayServer(world_scene=world).start()
        try:
            route = srv.provision_route(account="pilot", account_id=88, character_id=91, character_name="pilot",
                                        default_xyz=[20.0, 0.0, 20.0])
            blob = encode_player_save(only_id=91, account_id=89, scene_id=80, position_xyz=[20, 0, 20])
            srv.control_plane.write_v11_save("91", blob)
            with NativeGatewayClient(srv.address) as cli:
                cli.handshake(route["client_id"], route["route_password"])
                self.assertEqual(cli.gms_login("pilot", "pw")["result_code"], 1)
                cli.gms_select_character(route["character_id"])
                self.assertFalse(cli.gms_enter_world()["success"])
            self.assertEqual(srv.snapshot()["world"]["members"], [])
            self.assertEqual(srv.control_plane.read_v11_save("91"), blob)
        finally:
            srv.stop()

    def test_constructed_world_rejects_wrong_scene_before_registering_character(self):
        scene = SimpleNamespace(entry=SimpleNamespace(scene_id=80),
                                components={"height": SimpleNamespace(height=lambda x, z: 4.0)})
        world = GatewayScene(scene, {"instance_id": 1, "area_list_ids": [980]}, SimpleNamespace(objects={}), 1)
        srv = NativeGatewayServer(world_scene=world).start()
        try:
            route = srv.provision_route(account="other", account_id=88, character_id=91, character_name="wrong",
                                        scene_id=81, default_xyz=[20.0, 0.0, 20.0])
            with NativeGatewayClient(srv.address) as cli:
                cli.handshake(route["client_id"], route["route_password"])
                self.assertEqual(cli.gms_login("other", "pw")["result_code"], 1)
                cli.gms_select_character(route["character_id"])
                self.assertFalse(cli.gms_enter_world()["success"])
            self.assertEqual(srv.snapshot()["world"]["members"], [])
            self.assertIsNone(srv.control_plane.read_v11_save("91"))
        finally:
            srv.stop()

    def test_hello_rejects_unknown_and_wrong_password_routes_with_native_close_reasons(self):
        srv = NativeGatewayServer().start()
        try:
            route = srv.provision_route(
                account="botbad",
                account_id=101,
                character_id=20001,
                character_name="测试角色",
                route_password=0xAABBCCDD,
            )
            with NativeGatewayClient(srv.address) as cli:
                with self.assertRaises(GatewayProtocolError) as ctx_missing:
                    cli.handshake(client_id=999999, route_password=0)
                self.assertEqual(ctx_missing.exception.reason_code, 3)

            with NativeGatewayClient(srv.address) as cli:
                with self.assertRaises(GatewayProtocolError) as ctx_pwd:
                    cli.handshake(client_id=route["client_id"], route_password=0x11111111)
                self.assertEqual(ctx_pwd.exception.reason_code, 2)
            self.assertEqual(srv.snapshot()["handshake_rejections"],
                             {"clientid_not_exist": 1, "route_password_mismatch": 1})
        finally:
            srv.stop()

    def test_end_to_end_udp_handshake_gms_world_chat_ooo_and_v11_restart_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_dir = Path(tmp)
            terrain = lambda scene_id, x, z: round(10.0 + x * 0.01 + z * 0.01, 4)

            srv = NativeGatewayServer(save_dir=save_dir, terrain_lookup=terrain, default_scene_id=202).start()
            try:
                alpha_ticket = srv.provision_route(
                    account="botalpha",
                    account_id=1001,
                    character_id=35465847065742781,
                    character_name="巡线甲",
                    default_xyz=[100.0, 0.0, 200.0],
                )
                beta_ticket = srv.provision_route(
                    account="botbeta",
                    account_id=1002,
                    character_id=35465847065742782,
                    character_name="巡线乙",
                    default_xyz=[150.0, 0.0, 250.0],
                )

                with NativeGatewayClient(srv.address) as alpha, NativeGatewayClient(srv.address) as beta:
                    # 1. Full DH + QuickCrypt handshake & NOOP keepalive
                    alpha.handshake(alpha_ticket["client_id"], alpha_ticket["route_password"])
                    beta.handshake(beta_ticket["client_id"], beta_ticket["route_password"])
                    noop1 = alpha.send_noop(stage=0)
                    self.assertEqual(noop1.stage, 1)

                    # 2. GMS LOGIN -> CHARINFO -> SELECT -> START -> CONFIRM
                    for client, ticket, acc in (
                        (alpha, alpha_ticket, "botalpha"),
                        (beta, beta_ticket, "botbeta"),
                    ):
                        login_res = client.gms_login(acc, "pw")
                        self.assertEqual(login_res["result_code"], 1)
                        self.assertEqual(login_res["account_id"], ticket["account_id"])
                        cinfo = client.gms_query_character_info()
                        self.assertEqual(cinfo["character_id"], ticket["character_id"])
                        sel = client.gms_select_character(ticket["character_id"])
                        self.assertEqual(sel["result_code"], 1)
                        enter = client.gms_enter_world()
                        self.assertTrue(enter["success"])

                    # 3. World MOVE + STOP
                    area_id = (1 << 63) | 7
                    alpha.world_move(112.5, 13.0, 218.5, area_id)
                    alpha.world_stop()
                    evidence = next(row for row in srv.snapshot()["sessions"]
                                    if row["character_id"] == alpha_ticket["character_id"])
                    self.assertTrue(evidence["handshake_complete"] and evidence["logged_in"] and evidence["in_world"])
                    self.assertEqual(evidence["selected_character_id"], alpha_ticket["character_id"])
                    self.assertEqual(evidence["moves_applied"], 1)

                    # 4. Private chat over Safe channel 1, including >1017B fragmentation & out-of-order delivery
                    long_text = "跨线加密消息_" * 220  # >2000 GB18030 bytes -> 2+ SafeSender fragments
                    beta_sender = beta.senders[1]
                    beta_cipher = beta.tx_ciphers[1]
                    chat_payload = nt.encode_private_chat_req("巡线甲", long_text)
                    frames = beta_sender.queue(chat_payload, lambda p: beta_cipher.transform(p, decrypt=False))
                    self.assertGreaterEqual(len(frames), 2)
                    # Deliver tail fragments first, then fragment 0 (real UDP out-of-order test)
                    for raw in reversed(frames[1:]):
                        beta.send_raw_datagram(raw)
                    beta.send_raw_datagram(frames[0])
                    deadline_ack = srv.retransmit_interval + 2.0
                    import time
                    end = time.monotonic() + deadline_ack
                    while beta_sender.pending and time.monotonic() < end:
                        beta.pump_once()
                    self.assertFalse(beta_sender.pending)

                    delivered = alpha.recv_private_chat(timeout=3.0)
                    self.assertEqual(delivered["sender"], "巡线乙")
                    self.assertEqual(delivered["text"], long_text)

                    # 5. Return to selection triggers v11 save flush to disk
                    end_res = alpha.world_return_to_selection(ping=18)
                    self.assertTrue(end_res["success"])
                    self.assertFalse(next(row for row in srv.snapshot()["sessions"]
                                          if row["character_id"] == alpha_ticket["character_id"])["in_world"])
                    alpha.close()
                    beta.close()
            finally:
                srv.stop()

            # 6. Restart a fresh server on the same save_dir and verify coordinate restoration
            srv2 = NativeGatewayServer(save_dir=save_dir, terrain_lookup=terrain, default_scene_id=202).start()
            try:
                alpha_ticket2 = srv2.provision_route(
                    account="botalpha",
                    account_id=1001,
                    character_id=35465847065742781,
                    character_name="巡线甲",
                    default_xyz=[0.0, 0.0, 0.0],
                )
                with NativeGatewayClient(srv2.address) as alpha2:
                    alpha2.handshake(alpha_ticket2["client_id"], alpha_ticket2["route_password"])
                    alpha2.gms_login("botalpha", "pw")
                    alpha2.gms_select_character(alpha_ticket2["character_id"])
                    enter2 = alpha2.gms_enter_world()
                    self.assertTrue(enter2["success"])
                    snap_stub = SimpleNamespace(
                        scenes={
                            202: SimpleNamespace(
                                components={
                                    "height": SimpleNamespace(
                                        sample=lambda x, z: terrain(202, x, z),
                                        height=lambda x, z: terrain(202, x, z),
                                    )
                                }
                            )
                        }
                    )
                    restored = srv2.control_plane.restore_and_land(
                        snap_stub,
                        alpha_ticket2["character_id"],
                    )
                    fields = restored["decoded"]["safe_fields"]
                    self.assertEqual(restored["landing"]["status"], "restored_saved_position")
                    self.assertAlmostEqual(fields["last_pos_x"], 112.5, places=3)
                    self.assertAlmostEqual(fields["last_pos_y"], 13.31, places=3)
                    self.assertAlmostEqual(fields["last_pos_z"], 218.5, places=3)
            finally:
                srv2.stop()


if __name__ == "__main__":
    unittest.main()
