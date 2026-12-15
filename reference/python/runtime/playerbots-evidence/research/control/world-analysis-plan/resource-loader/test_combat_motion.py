"""Scene 133 movement and cast transitions, including archived world frames 548–552."""

from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

PLAN = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PLAN / name) for name in ("resource-loader", "batch1-table-reader", "batch2-table-loader",
                                              "area-entry-registration", "area-resource-query", "startup-config")]
sys.path.insert(0, str(PLAN.parents[3]))
import native_transport as nt
from gateway_scene import GatewayScene
from refresh_marker_navigation import skill_ground_point
from native_gateway_server import GatewayPeerSession, NativeGatewayServer, TrialImpact
from player_save_codec import (
    append_player_quest_unit, encode_player_save, read_player_attributes, update_player_attributes,
    update_player_quest_status,
)
from rust_position_worker import PositionCheckpoint
from trial_combat import Crystal, MeleeCombo, MeleeStage, TrialCombat, TrialSkill


REQUEST = bytes.fromhex("4a02a70f2a0000000000000000000000000000000000000000000000"
                        "168825446157ae43ad0fea431700000000002022e2000000")
SYNC = bytes.fromhex("71814b0008168825446157ae43ad0fea4317000000000020223d0a573e")
STOP = bytes.fromhex("71874b00000000000003a44636e200")
MOVE = bytes.fromhex("71814b00013fd42544c8f19140eae7ea431600000000002022ec51b83d")


class RideSeatTests(unittest.TestCase):
    @staticmethod
    def manager(passengers):
        ride = [""] * 37
        ride[4:7] = "10", passengers, "5"
        tables = {85: {7: ride}, 84: {i: [""] * 18 + [str(i - 9)] for i in (10, 11, 12)}}
        return SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tables[t][k])))

    def test_extra_passengers_reuse_last_link_without_changing_seat(self):
        from ride_skills import RideSeat
        manager = self.manager("11*12")
        seats = [RideSeat.attach(manager, 7, 89, seat) for seat in range(1, 6)]
        self.assertEqual([s.allowed for s in seats], [{1}, {2}, {3}, {3}, {3}])
        self.assertEqual(seats[-1].seat, 5)
        self.assertEqual(seats[-1].check(7, 12, False), 0x37B)
        with self.assertRaises(ValueError):
            RideSeat.attach(manager, 7, 89, 6)

    def test_no_passenger_links_never_grants_driver_permissions(self):
        from ride_skills import RideSeat
        with self.assertRaises(ValueError):
            RideSeat.attach(self.manager(""), 7, 89, 2)


class PracticeMapTests(unittest.TestCase):
    def test_missing_return_marker_falls_back_only_for_practice_subareas(self):
        scene = SimpleNamespace(entry=SimpleNamespace(scene_id=133))
        areas = {"area_list_ids": [243, 2200, 2201]}
        row = SimpleNamespace(cells=[""] * 19 + ["playerfuhuodian"])
        combat = Mock()
        combat.manager.table.return_value.row.return_value = row
        for enabled in (False, True):
            objects = SimpleNamespace(objects={73: {"practice_sentry": True}} if enabled else {})
            world = GatewayScene(scene, areas, objects, 1, trial_combat=combat)
            spawn = [660.33, 348.576, 463.841]
            world._return_markers = {"playerbegin": ({"position": spawn},)}
            with patch("gateway_scene.resolve_scene_placement", side_effect=lambda scene, xyz: xyz):
                for area in (2200, 2201):
                    if enabled:
                        self.assertEqual(world.revival_position(area), spawn)
                    else:
                        with self.assertRaises(ValueError):
                            world.revival_position(area)
                with self.assertRaises(ValueError):
                    world.revival_position(243)
                world._return_markers["playerfuhuodian"] = ({"position": [100, 101, 102]},)
                self.assertEqual(world.revival_position(2200), [100, 101, 102])


class SkillGroundTests(unittest.TestCase):
    def setUp(self):
        # Rectangle beneath a platform, as at the live 3061 click in scene 133.
        mesh = {"vertices": [(660., 348.67, 470.), (660., 348.67, 475.), (665., 348.67, 470.)],
                "faces": [(0, 1, 2)], "links": {}}
        node = SimpleNamespace(area_id=(1 << 63) | (1 << 61) | (1 << 54), state=1)
        self.nav = SimpleNamespace(requests=["area/02020.dnm"], components={
            "area/02020.dnm": mesh, "area/height.float": SimpleNamespace(height=lambda x, z: 0.),
            "area/recttree.drt": SimpleNamespace(root=node, area_of=lambda x, z: node)})
        self.rect = node.area_id
        self.caster = (661., 348.67, 471.)

    def test_zero_height_ground_click_selects_platform_not_terrain(self):
        for hint in (0, self.rect, 0x2220000000000fff):
            xyz, area = skill_ground_point(self.nav, (661.883, 0, 471.796), hint, self.caster)
            self.assertEqual(area, 0x2220000000000000)
            self.assertAlmostEqual(xyz[1], 348.67, places=4)

    def test_only_a_triangle_containing_the_click_can_supply_its_height(self):
        xyz, area = skill_ground_point(self.nav, (667, 0, 475), 0x2220000000000000, self.caster)
        self.assertEqual((xyz, area), ((667., 0., 475.), self.rect))
        with self.assertRaises(ValueError):
            skill_ground_point(self.nav, (660, float("nan"), 471), self.rect, self.caster)

    def test_overlapping_platforms_use_verified_hint_or_caster_layer(self):
        self.nav.requests.append("area/02021.dnm")
        self.nav.components["area/02021.dnm"] = {
            "vertices": [(660., 342., 470.), (660., 342., 475.), (665., 342., 470.)],
            "faces": [(0, 1, 2)], "links": {}}
        point = (661., 0., 471.)
        lower = 0x2220000100000000
        self.assertEqual(skill_ground_point(self.nav, point, lower, self.caster)[0][1], 342.)
        self.assertEqual(skill_ground_point(self.nav, point, 0, self.caster)[1], 0x2220000000000000)
        with self.assertRaises(ValueError):
            skill_ground_point(self.nav, point, 0, (661., 345., 471.))


class TeacherReplayTests(unittest.TestCase):
    def test_only_well_formed_sight_envelopes_are_skipped_while_waiting_for_quest(self):
        from verify_original_client_entry import teacher_reply

        enters = [struct.pack("<BBHH106x", 0x70, 0xB4, 9, 24954),
                  bytes.fromhex("70850900220000000000000000000000000000"),
                  struct.pack("<BBHHffQBHIf", 0x70, 0xBC, 7, 1, 1, 2, 3, 0, 0, 0, 0)]
        exits = [bytes.fromhex("7080090002"), bytes.fromhex("70d000070002")]
        replies = [bytes.fromhex(x) for x in ("70b64b0064000000", "70ff0302017c1000000164000000",
                                              "70ba0160090700", "70b704600901", "70b714370003000000", "70ba320300")]
        stream = [*enters, *replies[:2], *exits, *replies[2:]]
        self.assertEqual(list(filter(teacher_reply, stream)), replies)
        self.assertTrue(all(teacher_reply(p[:-1]) for p in enters + exits))
        self.assertTrue(teacher_reply(bytes.fromhex("7080090001")))
        self.assertTrue(teacher_reply(bytes.fromhex("70850900080000000000000000000000000000")))


class CombatMotionTests(unittest.TestCase):
    def setUp(self):
        self.combat = combat = TrialCombat.__new__(TrialCombat)
        combat.critical_draw = lambda limit: limit - 1
        combat.skills = {
            4007: TrialSkill(7.5, 8706, 1, 5, 0, 2, 0, 0.6, 0.3, 1.12, auto_approach=True),
            4001: TrialSkill(9, 20, 1, 22, 13, 0, 1.44, 1.96, 0.3, auto_approach=True),
        }
        combat.character_size = lambda _: 0.3
        combat.character_appearance = lambda _: {22: "35", 23: "90", 38: "70"}
        combat.can_cast = lambda save, skill, states=(), *, ride=None: read_player_attributes(save)[8] >= combat.skills[skill].cost
        # World frame 179, template 24972, object 42.
        self.crystal = Crystal((667.5670166015625, 348.6003112792969, 475.84600830078125),
                               0x2220000000000105, 11, size=0.4)
        combat.crystals = {42: self.crystal}
        self.world = SimpleNamespace(
            trial_combat=combat, player_auto_ids={1: 75}, update_member=Mock(),
            move_position=lambda peer, xyz: (xyz[0], peer.position_xyz[1], xyz[2]),
            approach_path=lambda peer, old, xyz: (old, xyz),
            preview_navigation_id=lambda xyz: 0x2220000000000017,
            straight_ground_move=lambda peer, old, xyz: (xyz, 0x2220000000000016),
        )
        self.srv = srv = NativeGatewayServer(world_scene=self.world, preview_world_entry=True)
        self.addCleanup(srv.stop)
        srv.position_worker = Mock()
        srv.position_worker.move.side_effect = lambda role, pos, xyz: PositionCheckpoint(1, pos.revision + 1, xyz)
        self.sent = []
        srv._queue_world_preview = lambda peer, data: self.sent.append(data)
        self.actor = actor = GatewayPeerSession(("127.0.0.1", 1), 1, 1, "pilot", 1, 1, "pilot", b"", 133, 1)
        actor.senders = {0: nt.SafeSender(1)}
        actor.in_world = actor.original_client = True
        actor.preview_visible = {42: "npc"}
        actor.position_xyz = list(struct.unpack_from("<fff", SYNC, 5))
        actor.rust_position = PositionCheckpoint(1, 0, tuple(actor.position_xyz))
        actor.saved_entry_blob = update_player_attributes(encode_player_save(), {0: 57, 7: 100, 8: 160})
        actor.action_seed, actor.yaw = struct.unpack_from("<IH", STOP, 9)
        srv.online_by_char_name["pilot"] = actor

    def send(self, request=REQUEST, at=100):
        with patch("native_gateway_server.time.monotonic", return_value=at):
            self.srv._dispatch_world(self.actor, request)

    def poll(self, at):
        with patch("native_gateway_server.time.monotonic", return_value=at):
            self.srv._poll_trial_casts()

    def slow_observer(self):
        peer = GatewayPeerSession(("127.0.0.1", 2), 2, 2, "watch", 2, 2, "watch", b"", 133, 1)
        peer.senders = {0: nt.SafeSender(1)}
        peer.senders[0].next_sequence = peer.senders[0].window
        peer.preview_visible = {42: "npc"}
        self.srv.online_by_char_name["watch"] = peer
        watched = []
        self.srv._queue_world_preview = lambda recipient, data: (
            watched if recipient is peer else self.sent).append(data)
        return peer, watched

    def test_slow_observer_does_not_hold_up_a_kill_or_receive_private_rewards(self):
        peer, watched = self.slow_observer()
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat, TrialImpact(99, 42, 4007, 0), 99))
        self.assertEqual(self.crystal.health, 6)
        self.assertEqual(len(peer.pending_npc_hits[42][1]), 2)
        self.prepare_trial_drop()
        self.assertEqual(self.crystal.owner, self.actor.character_id)
        self.assertEqual(len(peer.pending_npc_hits), 1)
        sender = peer.senders[0]
        sender.next_sequence = sender.window - 4
        self.srv._flush_observed_hits(self.combat)
        self.assertFalse(watched)
        sender.next_sequence = sender.window - 5
        self.srv._flush_observed_hits(self.combat)
        self.srv._flush_observed_hits(self.combat)
        self.assertEqual(watched, self.sent[-7:-2])
        self.assertFalse(peer.pending_npc_hits)

    def test_slow_observer_discards_hits_on_exit_or_generation_change(self):
        peer, watched = self.slow_observer()
        hit = TrialImpact(99, 42, 4007, 0)
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat, hit, 99))
        peer.preview_visible.clear()
        self.srv._flush_observed_hits(self.combat)
        self.assertFalse(peer.pending_npc_hits)
        peer.preview_visible[42] = "npc"
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat, hit, 100))
        self.crystal.generation += 1
        peer.senders[0].next_sequence = 0
        self.srv._flush_observed_hits(self.combat)
        self.assertFalse(peer.pending_npc_hits)
        self.assertFalse(watched)

    def test_warrior_lucky_method_hits_twice_and_limits_each_pulse_to_five_targets(self):
        normal = (MeleeStage(2, .8, .36, 50, 5, 180), MeleeStage(3, .6, .2, 50, 5, 180),
                  MeleeStage(5, 1.28, .8, 80, 5, 180))
        lucky = MeleeStage(6, 1.6, .64, 80, 1, 180, True, (1.28,), 5)
        combo = MeleeCombo(normal, lucky, .08, 0, 1)
        self.combat.skills[2001] = TrialSkill(.75, 0, 0, 0, 0, 0, 0, .44, 0, melee=combo)
        self.combat.crystals = {k: Crystal((0.5, 0, 0), 1, 40, physical_defense=3) for k in range(42, 48)}
        self.actor.preview_visible = dict.fromkeys(self.combat.crystals, "npc")
        self.actor.position_xyz = (0, 0, 0)
        self.actor.saved_entry_blob = update_player_attributes(self.actor.saved_entry_blob, {1: 1, 3: 11, 14: 100})
        self.combat.levels = {1: SimpleNamespace(physical_factor=11)}
        with (patch("trial_combat.flat_equipment_attributes", return_value={0: 0, 14: 6}),
              patch("trial_combat.secrets.randbits", return_value=48),
              patch("native_gateway_server.secrets.randbelow", return_value=5)):
            self.send(REQUEST[:2] + struct.pack("<H", 2001) + REQUEST[4:])
            for tick in range(1, 71):
                self.poll(100 + tick * .04000001)
                if tick in (53, 54, 69, 70):
                    pulses = int(tick >= 54) + int(tick >= 70)
                    self.assertEqual([c.health for c in self.combat.crystals.values()],
                                     [34 - 5 * pulses] + [40 - 5 * pulses] * 4 + [40])

    def test_fire_cost_is_paid_once_before_the_later_jump_decision(self):
        self.combat.skills[4014] = TrialSkill(7.5, 3, 1, 25, 14, 0, .2, 2.08, .3,
                                             alternate_release_delay=2.08, jump_chance=2,
                                             jump_method=0x85, jump_delay=1.72)
        self.actor.position_xyz = self.crystal.position
        self.srv._checkpoint_trial_save = lambda peer, save: setattr(peer, "saved_entry_blob", save)
        with patch("trial_combat.secrets.randbits", return_value=48):
            self.send(REQUEST[:2] + struct.pack("<H", 4014) + REQUEST[4:])
            for tick in range(1, 45):
                self.poll(100 + tick * .04000001)
                self.assertEqual(read_player_attributes(self.actor.saved_entry_blob)[8], 160 if tick < 6 else 146)
                self.assertEqual([p[8] for p in self.sent if p[1] == 0x88], [0] if tick < 44 else [0, 0x85])
        self.assertEqual(sum(p[1] == 0xB6 for p in self.sent), 1)

    def test_spell_damage_rounds_effect_and_flat_roll_separately(self):
        self.assertEqual([self.combat.spell_noncritical(1, 60, 22, luck, 100, 1, 1, 3)
                          for luck in range(100, 120)], [21] * 5 + [22] * 5 + [23] * 9 + [24])
        self.assertEqual(self.combat.spell_noncritical(3, 55, 25, 107, 130, 0, 1, 3), 35)

    def prepare_trial_drop(self):
        self.crystal.respawn_seconds = 10
        self.combat.loot_reach = .5
        self.combat.loot_task_reach = 20
        self.combat.item = 880
        self.actor.saved_entry_blob = update_player_quest_status(
            append_player_quest_unit(self.actor.saved_entry_blob, 2401, 1, 0), 2401, 2)
        self.actor.position_xyz = (666.6, 348.6, 475.8)
        x, y, z = self.crystal.position
        obj = dict(object_id=42, kind="npc", template_id=24972, npc_name="天晶石", npc_level=1,
                   navigation_id=hex(self.crystal.navigation), position_xz=(x, z), ground_height=y, portal_yaw=0)
        self.world = GatewayScene(None, {}, SimpleNamespace(objects={42: obj}), 1, trial_combat=self.combat)
        self.world.next_player_auto_id = 75
        self.world.update_member(self.actor, self.actor.position_xyz)
        self.world._ground_segment = lambda start, end: (end, self.crystal.navigation)
        self.srv.world_scene = self.world
        self.srv.preview_sight_radius = 16
        self.srv.control_plane.write_v11_save = Mock()
        impact = TrialImpact(100, 42, 4001, 0)
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat, impact, 100))
        self.assertEqual([p[1] for p in self.sent[-7:]], [0x85, 0x91, 0x85, 0x86, 0x80, 0x8D, 0xB7])
        self.assertEqual(self.sent[-3], bytes.fromhex("71802a0001"))
        self.assertEqual((self.crystal.health, self.crystal.owner, self.crystal.remove_at), (0, 1, 700))

    def test_frames_591_to_846_corpse_and_successor_can_coexist_and_return_to_original_marker(self):
        self.prepare_trial_drop()
        self.crystal.clear_drop(106.5, collected=True)
        self.poll(109.999)
        self.assertEqual(set(self.combat.crystals), {42})
        self.poll(110)
        self.assertEqual(set(self.actor.preview_visible), {42, 76})
        self.assertEqual(self.sent[-4], bytes.fromhex("718e4c00000000000000000000"))
        self.assertEqual(self.sent[-3][:6], bytes.fromhex("71b44c008c61"))
        self.assertEqual(self.sent[-2], bytes.fromhex("71984c00") + bytes(32))
        self.assertEqual(self.sent[-1][:5], bytes.fromhex("71854c0022"))
        successor = self.combat.crystals[76]
        self.assertEqual(successor.position, (667.75, self.crystal.position[1], 475.25))
        self.assertEqual((successor.health, successor.generation), (11, 1))
        self.poll(111.5)
        self.assertEqual(self.sent[-1], bytes.fromhex("71802a0002"))
        self.assertEqual(set(self.actor.preview_visible), {76})
        self.actor.saved_entry_blob = update_player_quest_status(self.actor.saved_entry_blob, 2401, 1)
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat, TrialImpact(120, 76, 4001, 1), 120))
        self.assertEqual((successor.owner, successor.remove_at), (None, 125))
        self.poll(125)
        self.assertEqual(self.sent[-1], bytes.fromhex("71804c0002"))
        self.poll(130)
        self.assertEqual(set(self.combat.crystals), {77})
        self.assertEqual(self.combat.crystals[77].position, self.crystal.position)
        self.assertEqual(self.combat.crystals[77].generation, 2)

    def prepare_distant_drop(self, distance=5):
        self.prepare_trial_drop()
        x, y, z = self.crystal.position
        self.actor.position_xyz = (x - distance, y, z)
        self.world.approach_path = lambda peer, start, end: (start, end)
        self.world.straight_ground_move = lambda peer, start, end: self.world._ground_segment(start, end)
        self.world.preview_navigation_id = lambda xyz: self.crystal.navigation
        self.actor.rust_position = PositionCheckpoint(1, 0, self.actor.position_xyz)
        self.sent.clear()
        return struct.pack("<BBH24x", 0x4A, 7, 42)

    def test_distant_loot_waits_for_arrival_and_keeps_old_id_when_successor_spawns(self):
        request = self.prepare_distant_drop()
        self.send(request, 109)
        approach = self.actor.trial_approach
        self.assertEqual(approach.skill_id, 18)
        self.assertAlmostEqual(self.crystal.position[0] - approach.motion.destination[0], .401, places=4)
        self.send(request, 109.1)
        self.assertIs(self.actor.trial_approach, approach)
        self.assertEqual([p[1] for p in self.sent], [0x81, 0x87, 0x81])
        self.poll(110)
        self.assertIsNone(self.actor.loot_target)
        self.assertEqual(set(self.combat.crystals), {42, 76})
        self.send(bytes.fromhex("290e00000000000000"), 110.1)
        self.srv.control_plane.write_v11_save.assert_called_once()
        self.poll(116)
        self.assertIsNone(self.actor.trial_approach)
        self.assertEqual(self.actor.loot_target, 42)
        self.assertEqual(self.sent[-3][:5], bytes.fromhex("71ba072a00"))
        self.assertEqual(self.combat.crystals[76].health, 11)
        self.assertFalse(self.actor.trial_impacts)

    def test_drop_expiry_cancels_approach_and_too_far_or_unowned_does_not_start(self):
        request = self.prepare_distant_drop(21)
        self.send(request, 101)
        self.assertIsNone(self.actor.trial_approach)
        self.assertEqual(self.sent[0][:5], bytes.fromhex("71ba008a00"))
        self.actor.position_xyz = (663, 348.6, 475.8)
        self.crystal.owner = 2
        self.send(request, 102)
        self.assertIsNone(self.actor.trial_approach)
        self.crystal.owner = 1
        self.send(request, 699)
        self.assertIsNotNone(self.actor.trial_approach)
        self.poll(700)
        self.assertIsNone(self.actor.trial_approach)
        self.assertIsNone(self.actor.loot_target)
        self.assertFalse(self.actor.moving)

    def test_unclaimed_drop_reentry_window_exhaustion_and_expiry(self):
        self.prepare_trial_drop()
        self.actor.position_xyz = (0, 0, 0)
        self.srv._refresh_preview_sight()
        self.assertNotIn(42, self.actor.preview_visible)
        self.actor.position_xyz = self.crystal.position
        self.srv._refresh_preview_sight()
        self.assertEqual(self.sent[-1], bytes.fromhex("718d2a00000100007003"))
        self.send(struct.pack("<BBH24x", 0x4A, 7, 42), 109)
        self.assertEqual(self.actor.loot_target, 42)
        sender = self.actor.senders[0]
        sender.next_sequence = sender.window
        self.poll(110)
        self.assertEqual(set(self.combat.crystals), {42, 76})
        self.assertEqual(set(self.actor.preview_visible), {42})
        sender.next_sequence = 0
        self.poll(110.04)
        self.assertEqual(set(self.actor.preview_visible), {42, 76})
        self.assertEqual(self.actor.loot_target, 42)
        self.send(bytes.fromhex("290e00000000000000"), 700)
        self.srv.control_plane.write_v11_save.assert_called_once()
        self.poll(700)
        self.assertIsNone(self.actor.loot_target)
        self.assertEqual(set(self.combat.crystals), {76})
        self.assertFalse(self.world.pending_respawns)

    def test_failed_pickup_and_stale_attack_cannot_consume_or_duplicate_a_drop(self):
        self.prepare_trial_drop()
        saved = self.actor.saved_entry_blob
        last = len(self.sent)
        self.assertTrue(self.srv._resolve_trial_impact(self.actor, self.combat,
                                                      TrialImpact(101, 42, 4001, 0), 101))
        self.assertEqual(len(self.sent), last)
        self.assertEqual(self.world.pending_respawns[42][0], 110)
        self.send(struct.pack("<BBH24x", 0x4A, 7, 42), 101)
        self.assertEqual(self.actor.loot_target, 42)
        pickup = bytes.fromhex("290e00000000000000")
        self.actor.position_xyz = (660, 348.6, 475.8)
        self.send(pickup, 102)
        self.srv.control_plane.write_v11_save.assert_called_once()
        self.actor.position_xyz = self.crystal.position
        self.srv.control_plane.write_v11_save.side_effect = OSError("checkpoint unavailable")
        with patch.object(self.combat, "collect", return_value=(saved, [bytes.fromhex("718d2a00000000000000")])):
            self.send(pickup, 103)
            self.assertEqual((self.crystal.owner, self.crystal.looted, self.crystal.remove_at), (1, False, 700))
            self.assertEqual(self.actor.saved_entry_blob, saved)
            self.assertEqual(self.actor.loot_target, 42)
            self.srv.control_plane.write_v11_save.side_effect = None
            self.send(pickup, 104)
            self.send(pickup, 104.1)
        self.assertEqual((self.crystal.owner, self.crystal.looted, self.crystal.remove_at), (None, True, 109))
        self.assertEqual(self.world.pending_respawns[42][0], 110)
        self.assertEqual(self.srv.control_plane.write_v11_save.call_count, 3)

    def test_captured_approach_starts_at_source_and_cast_waits_for_arrival(self):
        # Scene 133, 02020.dnm, faces 23 → 22 → 21 → 20 → 25 → 5 → 6 → 261.
        crossings = ((662.1984252929688, 468.2248229980469), (663.7877807617188, 470.4810485839844),
                     (664.4679565429688, 471.4465637207031), (664.4949340820312, 471.4848937988281),
                     (664.6280517578125, 471.6738586425781), (665.9981689453125, 473.6188659667969),
                     (667.0052490234375, 475.04852294921875))
        self.world.approach_path = lambda peer, old, xyz: (old, *((x, 348.65, z) for x, z in crossings), xyz)
        self.send()
        self.send(at=100.1)
        sync, stop, move = self.sent
        self.assertEqual((sync, stop), (SYNC, STOP))
        # Compare ground X/Z, region and speed. Y varies across native ground packets.
        self.assertEqual(move[:9] + move[13:], MOVE[:9] + MOVE[13:])
        self.poll(100.199)
        self.assertEqual(self.actor.rust_position.revision, 0)
        for i in range(1, 5):
            self.poll(100 + i / 5)
            self.assertEqual(self.actor.rust_position.revision, i)
            self.assertIsNone(self.actor.pending_trial_cast)
        self.poll(101)
        self.assertEqual(self.actor.pending_trial_cast.skill_id, 4007)
        self.assertEqual(self.actor.rust_position.revision, 5)
        self.assertEqual(self.sent[-1][:5], SYNC[:5])
        self.poll(101.04)
        self.assertEqual(self.sent[-1][:9], bytes.fromhex("71884b00a70f2a0002"))

    def test_actor_offset_and_manual_stop_cancel_the_remaining_path(self):
        self.world.player_auto_ids[1] = 79
        self.send()
        self.send(bytes.fromhex("492a00"), 100.01)
        self.poll(100.04)
        self.assertEqual(self.actor.rust_position.revision, 1)
        self.send(nt.encode_world_stop(), 100.05)
        self.poll(102)
        self.assertIsNone(self.actor.pending_trial_cast)
        self.assertIsNone(self.actor.trial_approach)
        self.assertEqual(self.actor.rust_position.revision, 1)

    def test_attack_during_a_manual_move_uses_progress_instead_of_the_requested_endpoint(self):
        start = tuple(self.actor.position_xyz)
        self.send(nt.encode_world_move(*self.crystal.position, self.crystal.navigation))
        self.assertEqual(tuple(self.actor.position_xyz), start)
        self.assertEqual(self.sent[0][:5], bytes.fromhex("71814b0081"))
        self.poll(100.2)
        midway = tuple(self.actor.position_xyz)
        self.assertAlmostEqual(self.combat.horizontal_distance(start, self.crystal)
                               - self.combat.horizontal_distance(midway, self.crystal), 0.45)
        self.send(at=100.21)
        self.assertIsNone(self.actor.manual_motion)
        self.assertEqual(self.actor.trial_approach.motion.origin, midway)
        self.assertEqual(self.sent[1][5:17], struct.pack("<fff", *midway))
        self.assertIsNone(self.actor.pending_trial_cast)
        self.assertFalse(self.actor.trial_cooldowns)
        self.assertEqual(self.actor.moves_applied, 0)

    def test_running_slow_expires_on_the_correct_five_tick_sample(self):
        self.combat.speed_floor = -9500
        self.combat.effects_by_group = {35: SimpleNamespace(modifiers={(1, 28): -3000}),
                                        470: SimpleNamespace(modifiers={(1, 28): -7000})}
        x, y, z = self.actor.position_xyz
        self.send(nt.encode_world_move(x + 5, y, z, 0x2220000000000016))
        motion = self.actor.manual_motion
        self.srv._advance_ground_motion(self.actor, motion, 100.21)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .45)
        self.actor.timed_buffs.update({35: (1, 100.8), 470: (2, 100.6)})
        # One delayed poll includes .4 (floor), .6 (only 35), .8 (full).
        self.srv._advance_ground_motion(self.actor, motion, 100.81)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .45 * (1 + .05 + .7 + 1))
        self.assertAlmostEqual(motion.speed, .09)
        self.assertIs(self.actor.manual_motion, motion)
        # End between samples. A poll after expiry must still slow the last due sample.
        self.actor.timed_buffs[35] = 3, 101.05
        self.srv._advance_ground_motion(self.actor, motion, 101.1)
        self.assertAlmostEqual(motion.speed, .063)
        self.srv._advance_ground_motion(self.actor, motion, 101.21)
        self.assertAlmostEqual(motion.speed, .09)
        self.actor.timed_buffs[35] = 4, 103
        motion.skill_movement = True
        motion.speed = .16
        self.srv._advance_ground_motion(self.actor, motion, 101.41)
        self.assertAlmostEqual(motion.speed, .16)

    def test_gait_change_between_polls_keeps_completed_run_and_notifies_watcher(self):
        peer, watched = self.slow_observer()
        peer.preview_visible[75] = "player"
        x, y, z = self.actor.position_xyz
        self.send(nt.encode_world_move(x + 5, y, z, 0x2220000000000016))
        self.assertEqual(self.actor.move_method, 1)
        self.send(bytes.fromhex("4700"), 100.22)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .45)
        self.assertAlmostEqual(self.actor.manual_motion.speed, .035)
        self.assertEqual(self.sent[-1], bytes.fromhex("71844b0000"))
        self.assertEqual(peer.pending_move_methods, {75: 0})
        peer.senders[0].base = 1
        self.srv._poll_idle_movements()
        self.assertEqual(watched, [self.sent[-1]])
        self.send(bytes.fromhex("4706"), 100.24)
        self.assertEqual(self.actor.move_method, 0)
        self.send(bytes.fromhex("4701"), 100.42)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .45 + .175)
        self.assertAlmostEqual(self.actor.manual_motion.speed, .09)
        self.assertEqual(watched[-1], bytes.fromhex("71844b0001"))

    def test_cast_before_movement_poll_stops_at_validated_client_step(self):
        x, y, z = self.actor.position_xyz
        self.crystal.position = (x + 2, y, z)
        nav = 0x2220000000000016
        self.send(nt.encode_world_move(x + 4, y, z, nav))
        request = bytearray(REQUEST)
        struct.pack_into("<fffQ", request, 28, x + .57, y, z, nav)
        self.send(bytes(request), 100.25)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .57, places=4)
        self.assertEqual(self.sent[-1][:5], bytes.fromhex("71814b0008"))
        self.assertEqual(self.sent[-1][5:17], request[28:40])
        self.assertIsNone(self.actor.manual_motion)
        self.assertEqual(tuple(self.actor.position_xyz), tuple(self.actor.rust_position.xyz))

    def test_stop_and_cast_between_polls_use_fresh_origin_without_replaying_start(self):
        x, y, z = self.actor.position_xyz
        self.crystal.position = (x + 3, y, z)
        nav = 0x2220000000000016
        self.send(nt.encode_world_move(x + 5, y, z, nav))
        self.send(nt.encode_world_stop(), 100.82)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + 1.8)
        self.assertIsNone(self.actor.manual_motion)
        request = bytearray(REQUEST)
        struct.pack_into("<fffQ", request, 28, x + 2.005, y, z, nav)
        self.send(bytes(request), 100.84)
        self.assertEqual([p[4] for p in self.sent if p[1] == 0x81], [0x81, 8, 8])
        self.assertEqual(self.sent[-1][5:17], request[28:40])
        self.assertEqual(tuple(self.actor.position_xyz), self.actor.rust_position.xyz)

    def test_old_cast_sample_after_stop_cannot_rewind_the_completed_steps(self):
        x, y, z = self.actor.position_xyz
        nav = 0x2220000000000016
        self.crystal.position = (x + 3, y, z)
        self.send(nt.encode_world_move(x + 5, y, z, nav))
        self.send(nt.encode_world_stop(), 100.82)
        request = bytearray(REQUEST)
        struct.pack_into("<fffQ", request, 28, x, y, z, nav)
        self.send(bytes(request), 100.84)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + 1.8)
        self.assertEqual(self.sent[-1][:5], bytes.fromhex("71814b0008"))
        self.assertEqual(self.sent[-1][5:17], self.sent[-2][5:17])

    def test_arrival_filters_old_intermediate_step_but_allows_a_new_reverse_run(self):
        x, y, z = self.actor.position_xyz
        nav = 0x2220000000000016
        self.send(nt.encode_world_move(x + 1, y, z, nav))
        self.poll(100.82)
        self.assertIsNone(self.actor.manual_motion)
        request = bytearray(REQUEST)
        struct.pack_into("<fffQ", request, 28, x + .6, y, z, nav)
        task = nt.decode_world_skill_task(bytes(request))
        self.srv._cast_origin(self.actor, task, 100.84)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + 1)
        self.send(nt.encode_world_move(x - 2, y, z, nav), 100.85)
        self.srv._cast_origin(self.actor, task, 100.86)
        self.assertAlmostEqual(self.actor.position_xyz[0], x + .6, places=4)

    def test_predicted_cast_origin_needs_valid_surface_and_bounded_distance(self):
        x, y, z = self.actor.position_xyz
        nav = 0x2220000000000016
        for offset, area in ((.9, nav + 1), (2.6, nav), (1., 0)):
            request = bytearray(REQUEST)
            struct.pack_into("<fffQ", request, 28, x + offset, y, z, area)
            self.srv._cast_origin(self.actor, nt.decode_world_skill_task(bytes(request)), 100)
        self.assertEqual(self.actor.rust_position.revision, 0)

    def test_stale_or_unreachable_cast_position_cannot_rewind_or_redirect_a_run(self):
        x, y, z = self.actor.position_xyz
        nav = 0x2220000000000016
        self.send(nt.encode_world_move(x + 5, y, z, nav))
        for px, pz, area in ((x, z, nav), (x + 1, z, 0), (x + 1, z, nav + 1),
                             (x + 1, z + 1, nav), (x + 4, z, nav)):
            request = bytearray(REQUEST)
            struct.pack_into("<fffQ", request, 28, px, y, pz, area)
            self.srv._cast_origin(self.actor, nt.decode_world_skill_task(bytes(request)), 100.25)
            self.assertAlmostEqual(self.actor.position_xyz[0], x + .45)
            self.assertAlmostEqual(self.actor.position_xyz[2], z)
        self.assertEqual(self.actor.rust_position.revision, 1)

    def test_captured_manual_retarget_interrupts_chase_and_does_not_restart_it(self):
        self.send()
        self.poll(100.2)
        position = tuple(self.actor.position_xyz)
        self.send(bytes.fromhex("4a04010000000000781f2644000000001940eb431600000000002022"), 100.27)
        self.assertIsNone(self.actor.trial_approach)
        self.assertEqual(tuple(self.actor.position_xyz), position)
        self.assertEqual(self.sent[-1][:5], bytes.fromhex("71814b0081"))
        self.poll(103)
        self.assertEqual(self.actor.moves_applied, 1)
        self.assertIsNone(self.actor.manual_motion)
        self.assertFalse(self.actor.moving)
        self.assertIsNone(self.actor.pending_trial_cast)
        self.assertFalse(self.actor.trial_impacts)
        self.assertEqual(self.crystal.health, 11)

    def test_interrupted_walk_never_commits_a_rejected_checkpoint(self):
        from rust_position_worker import PositionWorkerError
        self.send(nt.encode_world_move(*self.crystal.position, self.crystal.navigation))
        start = self.actor.rust_position
        self.srv.position_worker.move.side_effect = PositionWorkerError("stale")
        self.poll(100.2)
        self.assertEqual(self.actor.rust_position, start)
        self.assertIsNone(self.actor.manual_motion)
        self.assertFalse(self.actor.moving)
        self.assertEqual(self.sent[-1], SYNC)
        self.assertEqual(self.srv.stats["rust_position_rejections"], 1)

    def test_target_loss_and_reuse_cancel_without_damage(self):
        for stage in ("approach", "cast", "flight"):
            with self.subTest(stage=stage):
                self.actor.position_xyz = list(struct.unpack_from("<fff", SYNC, 5))
                self.actor.trial_cooldowns.clear()
                self.send()
                if stage != "approach":
                    self.poll(101)
                    self.poll(101.05)
                if stage == "flight":
                    self.poll(101.66)
                    self.assertEqual(len(self.actor.trial_impacts), 1)
                self.crystal.generation += 1
                self.poll(101.7)
                self.poll(103)
                self.assertIsNone(self.actor.trial_approach)
                self.assertIsNone(self.actor.pending_trial_cast)
                self.assertIsNone(self.actor.trial_repeat)
                self.assertFalse(self.actor.trial_impacts)
                self.assertEqual(self.crystal.health, 11)

    def test_recheck_resources_after_chase_before_starting_lightning(self):
        self.crystal.position = (672, 348.6, 475)
        self.send(REQUEST[:2] + struct.pack("<H", 4001) + REQUEST[4:])
        self.assertEqual(self.actor.trial_approach.skill_id, 4001)
        self.actor.saved_entry_blob = update_player_attributes(self.actor.saved_entry_blob, {8: 12})
        self.poll(103)
        self.assertIsNone(self.actor.pending_trial_cast)
        self.assertFalse(self.actor.trial_cooldowns)
        self.assertFalse(self.actor.trial_impacts)
        self.assertEqual(self.sent[-2][:5], bytes.fromhex("71ba009300"))
        self.assertEqual(read_player_attributes(self.actor.saved_entry_blob)[8], 12)
