"""Actor-independent execution must not mutate saves or world objects."""

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import world_data  # Locate the offline table loader and archive dependencies.
from combat_effects import LossTimer, ShieldBalance, VitalLoss, next_loss
from skill_catalog import AreaEvent, BranchAction, BranchCast, BranchStep, ContactAction, GroundLine, HitState, MethodJump
from skill_runtime import (
    DamagePart, FlightSpec, GroundMotion, HitPosture, NpcGroundMotion, PursuitSpec, SkillPursuit, SkillHit, SkillTiming,
    TargetShift, in_arc, method_heading, select_targets, trigger_frames,
)


class ProbeHistoryTests(unittest.TestCase):
    def test_exit_rejects_late_samples_and_stale_removal(self):
        from skill_catalog import MovementObservation, ProbeHistory
        for generation in (0, 65536):
            history = ProbeHistory(5, 2)
            original = MovementObservation(5, 9, generation, 10, (0, 0, 0), 0, False)
            history.record(original)
            self.assertFalse(history.retire(6, 9, generation))
            self.assertIs(history.read(5, 9, generation, 10), original)
            self.assertTrue(history.retire(5, 9, generation))
            self.assertFalse(history.retire(5, 9, generation))
            with self.assertRaises(ValueError):
                history.read(5, 9, generation, 10)
            with self.assertRaises(ValueError):
                history.record(replace(original, at=11))
            replacement = replace(original, generation=generation + 1, at=12)
            history.record(replacement)
            self.assertFalse(history.retire(5, 9, generation))
            self.assertIs(history.read(5, 9, generation + 1, 12), replacement)

    def test_exact_pair_and_generation(self):
        from skill_catalog import MovementObservation, ProbeHistory, ScopePose
        for capacity in (1, 3):
            history = ProbeHistory(7, capacity)
            def pair(at, generation=1):
                return ScopePose.from_history(history, 7, (1, 1), (2, generation), at,
                    metres_per_yard=.25, pitch=0, segment_end=None, centres_coincide=False)
            pos = [1, 0, 0]
            source = MovementObservation(7, 1, 1, 10, pos, 90, False)
            pos[0] = 8
            target = replace(source, actor=2, position=(2, 0, 0), flying=True)
            history.record(source)
            history.record(target)
            history.record(replace(source, at=11, yaw=180))
            with self.assertRaises(ValueError):
                pair(11)
            with self.assertRaises(ValueError):
                pair(10.5)
            if capacity == 1:
                with self.assertRaises(ValueError):
                    pair(10)
            else:
                self.assertEqual(pair(10).spatial.origin, (1, 0, 0))
                self.assertEqual(pair(10).spatial.yaw, 90)
                self.assertTrue(pair(10).target_flying)
            history.record(replace(target, at=11, generation=2, flying=False))
            self.assertFalse(pair(11, 2).target_flying)
            with self.assertRaises(ValueError):
                pair(11)
            with self.assertRaises(ValueError):
                history.read(8, 2, 2, 11)
            with self.assertRaises(ValueError):
                history.record(replace(target, at=11))
            with self.assertRaises(ValueError):
                history.read(7, 2, 1, 10)


class MethodSourceTests(unittest.TestCase):
    def test_multi_self_summon_order_and_validation(self):
        from unittest.mock import patch
        from field_combat import melee_action, NpcSummon
        from skill_catalog import SkillDefinition, SkillMethod, SkillCatalog
        row = tuple({6: '20', 7: '1', 11: '1', 12: '1'}.get(i, '0') for i in range(60))
        events = tuple((str(i), '0', '20014', str(frame), '1', '42', '0', '0', '')
                       for i, frame in ((3, 10), (2, 5), (1, 5)))
        method = SkillMethod(1, row, events)
        definition = SkillDefinition(196, 1, ('0',) * 23 + ('4',), (method,))
        catalog = SkillCatalog(None).with_definition(definition)
        with patch.object(NpcSummon, 'read', side_effect=[1, 2, 3]):
            action = melee_action(catalog, 196, 1, .25)
        self.assertEqual(action.timing.releases, (.2, .2, .4))
        self.assertEqual([e.trigger[0] for e in action.events], ['2', '1', '3'])
        with patch.object(NpcSummon, 'read', side_effect=[1, 2, ValueError('bad last profile')]):
            with self.assertRaisesRegex(ValueError, 'bad last profile'):
                melee_action(catalog, 196, 1, .25)

    def test_only_final_npc_source_redirect_can_kill_the_caster(self):
        from skill_catalog import SkillCatalog, SkillDefinition, SkillMethod

        row = [""] * 61
        row[6], row[10], row[11], row[12] = "35", "10", "10", "1"
        hit = ("1", "0", "10001", "20", "1", "30", "0", "180", "")
        redirect = ("2", "4", "10011", "20", "0")
        death = ("3", "4", "20001", "20", "2")

        def compile_stage(*events, npc=True, mode=1):
            method = SkillMethod(1, tuple(row), events, target_mode=mode)
            definition = SkillDefinition(220, 1, (), (method,))
            return SkillCatalog(None)._area(definition, 0, .25, allow_locked=True, npc_source=npc)

        action = compile_stage(hit, redirect, death)
        self.assertEqual(action.timing.releases, (.8, 35 * .04))
        self.assertEqual(action.events[-1].death_reason, 2)
        self.assertTrue(action.events[-1].non_contact)
        for events in ((hit, redirect[:-1] + ("2",), death),
                       (hit, redirect, death[:-1] + ("7",)),
                       (hit, redirect, ("3", "0", "20001", "22", "1")),
                       (hit, ("2", "0", "10011", "19", "0"), death),
                       (hit, redirect, hit, death), (hit, redirect, death, hit),
                       (hit, ("2", "2", "10011", "0", "0"), death)):
            with self.subTest(events=events), self.assertRaises(ValueError):
                compile_stage(*events)
        with self.assertRaises(ValueError):
            compile_stage(hit, redirect, death, npc=False)
        with self.assertRaises(ValueError):
            compile_stage(hit, redirect, death, mode=7)

    def test_seat_only_changes_final_source(self):
        from skill_catalog import SkillMethod
        selector = ("10", "0", "10012", "0", "1", "0", "0", "0", "skill_1")
        hit = ("20", "0", "10001", "1", "1")
        original = SkillMethod(7, (), (selector, hit))
        active = original.bind_entry_source()
        ride = SimpleNamespace(car_actor=89)
        self.assertEqual(original.events, (selector, hit))
        self.assertEqual(active.events, (hit,))
        self.assertEqual(active.final_source(75), 75)
        self.assertEqual(active.final_source(75, ride), 89)
        self.assertEqual(active.unit_parent(0, 75, 42, ride=ride), 89)
        self.assertEqual(active.unit_parent(1, 75, 42, ride=ride), 42)
        self.assertEqual(active.unit_parent(2, 75, 42, ride=ride, creator=44), 44)
        self.assertIsNone(active.unit_parent(2, 75, 42, ride=ride))
        clear = (*selector[:4], "0", *selector[5:])
        cleared = SkillMethod(8, (), (clear,), car_source=True).bind_entry_source()
        self.assertEqual(cleared.final_source(75, ride), 75)

    def test_unsupported_switches_stay_out_of_the_entry_phase(self):
        from skill_catalog import SkillMethod
        selector = ("10", "0", "10012", "0", "1")
        for events in ((selector, selector), (("20", "0", "10002", "0", "1"), selector),
                       ((*selector[:3], "3", "1"),), ((*selector[:4], "2"),),
                       (("10", "2", "10012", "0", "1"),)):
            with self.subTest(events=events), self.assertRaises(ValueError):
                SkillMethod(7, (), events).bind_entry_source()


class NpcAnimationTests(unittest.TestCase):
    def setUp(self):
        from field_combat import NpcAnimation
        from skill_catalog import SkillDefinition, SkillMethod
        self.group, self.row = ["0"] * 25, ["0"] * 60
        self.row[4], self.row[6], self.row[10] = "124", "29", "30"

        def read(mode=1, events=()):
            method = SkillMethod(7, tuple(self.row), events, target_mode=mode)
            return NpcAnimation.read(SkillDefinition(196, 1, tuple(self.group), (method,)), .25)
        self.read = read

    def test_caster_enemy_and_ground_ranges(self):
        self.assertEqual(self.read().reach, 7.5)
        self.assertEqual(self.read(4).reach, 0)
        self.group[5] = "2"
        self.row[9] = "12"
        aimed = self.read()
        self.assertEqual((aimed.minimum, aimed.reach, aimed.can_position), (3, 7.5, True))
        self.assertFalse(aimed.in_range(3.99, .5, .5))
        self.assertTrue(aimed.in_range(4, .5, .5))
        ground = self.read(7)
        self.assertEqual((ground.distance, ground.reach), (7.5, 0))

    def test_animation_range_is_exclusive_after_both_sizes(self):
        action = self.read()
        self.assertTrue(action.in_range(8.499, .75, .25))
        self.assertFalse(action.in_range(8.5, .75, .25))
        self.assertFalse(action.in_range(8.501, .75, .25))
        self.group[5] = "2"
        self.assertFalse(self.read().in_range(100, .75, .25))
        self.assertTrue(self.read().can_position)
        self.row[10] = "0"
        self.assertTrue(self.read().in_range(100, .75, .25))

    def test_rejects_placeholders_real_effects_costs_and_unknown_conditions(self):
        self.row[4] = "0"
        with self.assertRaises(ValueError):
            self.read()
        events = (("1", "0", "30010"),)
        self.assertEqual(self.read(events=events).frames, 29)
        for kind in ("10001", "20012", "20024", "29999", "40000"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.read(events=(*events, ("2", "0", kind)))
        for row, index in ((self.group, 12), (self.row, 9), (self.row, 19), (self.row, 32), (self.row, 37)):
            row[index] = "1"
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.read(events=events)
            row[index] = "0"


class ThreatSearchTests(unittest.TestCase):
    def test_first_hated_uses_scene_order_without_the_random_slot_limit(self):
        from field_combat import ThreatSearch

        action = ThreatSearch(1, 0, 1, 1, True, True, 0, 40, 0, "hit", "retry",
                              exclude=17, first_hated=True)
        targets = {i: SimpleNamespace(auto_id=i, position=(1, 0, 1), pet=None,
                                      peer=SimpleNamespace(timed_buffs={})) for i in reversed(range(32))}
        hate = {i: i for i in range(1, 32)}
        targets[1].peer.timed_buffs[17] = (1, 5)
        targets[2].pet = object()
        unexpected = Mock(side_effect=AssertionError("unexpected visibility check or random draw"))

        def choose(at):
            return action.choose((0, 0, 0), targets, hate, 31, unexpected, unexpected, at=at)

        self.assertEqual(choose(4), (3, "hit", 1))
        self.assertEqual(choose(5), (1, "hit", 1))
        hate.clear()
        self.assertEqual(choose(5), (31, "retry", 25))


class SelfTriggerTests(unittest.TestCase):
    def test_source_duration_is_specific_to_the_trigger(self):
        from field_combat import SelfAction
        from skill_catalog import SkillMethod

        family, child = ["0"] * 24, ["0"] * 24
        family[3], child[2], child[8] = "21", "30", "1*38*10000"
        rows = {205: {17: family}, 204: {21: child}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))

        def read(duration, *, frame="5", target="0", phase="0", hit="0"):
            row = ["0"] * 61
            row[6], row[19] = "20", hit
            event = ("1", phase, "20024", frame, target, "17", duration, "0")
            method = SkillMethod(9, tuple(row), (event,), 1)
            definition = SimpleNamespace(key=8, methods=(method,), group=("0",) * 24)
            return SelfAction.read(manager, definition)

        action = read("20")
        self.assertEqual((action.frame, action.frames, action.states[0].seconds), (5, 20, 20))
        self.assertEqual(read("0").states[0].seconds, 30)
        for kwargs in (dict(frame="21"), dict(target="1"), dict(phase="2"), dict(hit="17")):
            with self.subTest(**kwargs), self.assertRaisesRegex(ValueError, "scheduled self trigger"):
                read("20", **kwargs)
        for duration in ("-1", "31"):
            with self.assertRaises(ValueError):
                read(duration)

    def test_recovery_coefficients_need_a_hit_trigger(self):
        from field_combat import SelfAction
        from skill_catalog import SkillMethod

        row = ["0"] * 61
        row[6] = "10"
        enter = SkillMethod(1, tuple(row), (("1", "0", "20024", "2", "0", "17", "0", "0"),), 1)
        row[32] = row[34] = "100"
        family, child = ["0"] * 24, ["0"] * 24
        family[3], child[2], child[8] = "21", "300", "0*15*100*0*29*100"
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(family if t == 205 else child))))

        def read(events):
            end = SkillMethod(2, tuple(row), events, 1)
            return SelfAction.read(manager, SimpleNamespace(key=5, methods=(enter, end), group=("0",) * 24))

        action = read(())
        self.assertEqual((action.frame, action.frames, action.states[0].seconds), (2, 20, 300))
        with self.assertRaises(ValueError):
            read((("2", "0", "10001", "4", "3", "0", "0", "0"),))
        row[33] = "200"
        with self.assertRaises(ValueError):
            read(())


class NpcHealingTests(unittest.TestCase):
    def compile_heal(self, events, *, repeat=3, extra=None):
        from field_combat import SelfAction
        from skill_catalog import SkillMethod

        row = ["0"] * 61
        row[6:9] = "30", "1", str(1 << 17)
        row[11:13] = "1", str(repeat)
        row[33:35] = "275", "85"
        for i, value in (extra or {}).items():
            row[i] = str(value)
        method = SkillMethod(9, tuple(row), tuple(events), 1, 4)
        definition = SimpleNamespace(key=8, methods=(method, method), group=("0",) * 24)
        return SelfAction.read(None, definition)

    def test_interval_starts_at_zero_and_resets_per_method(self):
        event = ("1", "1", "10001", "10", "3", "9", "0", "180", "")
        action = self.compile_heal([event])
        self.assertEqual((action.frame, action.frames), (0, 60))
        self.assertEqual([h.frame for h in action.healing_steps], [0, 10, 20, 30, 40, 50])
        self.assertTrue(all(h.double for h in action.healing_steps))
        fixed = ("2", "0", "10001", "2", "3", "0", "0", "0", "")
        action = self.compile_heal([event, fixed], repeat=2)
        self.assertEqual([h.frame for h in action.healing_steps], [0, 2, 30, 32])

    def test_unknown_events_and_non_self_probes_do_not_become_heals(self):
        heal = ("1", "0", "10001", "25", "3", "0", "0", "0", "")
        for i, value in ((1, "2"), (2, "20012"), (3, "31"), (4, "1"), (8, "5")):
            event = list(heal)
            event[i] = value
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.compile_heal([heal, event])
        for extra in ({7: 0}, {11: 0}, {12: 0}, {31: 100}, {34: 0}, {39: 1}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.compile_heal([heal], extra=extra)

    def test_heal_exit_runs_before_the_next_entry_even_when_the_probe_cap_is_met(self):
        from field_combat import HealStateChange, SelfHeal
        probe = ("1", "1", "10001", "10", "3", "0", "0", "0", "")
        leave = ("2", "4", "20006", "0", "0", "0", "44", "0")
        enter = ("3", "0", "20006", "0", "0", "0", "45", "0")
        steps = self.compile_heal([probe, leave, enter], repeat=1, extra={23: 5}).healing_steps
        self.assertEqual([s.frame for s in steps], [0, 0, 30, 30, 30, 60])
        self.assertEqual([s.exit_from for s in steps if isinstance(s, HealStateChange)], [None, 0, None, 30])
        self.assertEqual([s.dispel.groups for s in steps if isinstance(s, HealStateChange)],
                         [{45}, {44}, {45}, {44}])
        self.assertEqual([s.slots for s in steps if isinstance(s, SelfHeal)], [(), ()])

    def test_instant_slot_rejects_extra_effects_and_healing_rejects_other_exit_targets(self):
        from field_combat import HealSlot
        family, child = ["0"] * 25, ["0"] * 34
        family[3], family[4], child[2], child[13] = "10", "-1", "-2", "1000"
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(family if t == 205 else child))))
        self.assertEqual(HealSlot.read(manager, 1).restore, 1000)
        child[14] = "300"
        with self.assertRaises(ValueError):
            HealSlot.read(manager, 1)
        heal = ("1", "0", "10001", "2", "3", "0", "0", "0", "")
        leave = ("2", "4", "20006", "0", "1", "0", "44", "0")
        with self.assertRaisesRegex(ValueError, "healing state event"):
            self.compile_heal([heal, leave])

    def test_output_critical_received_and_double_order(self):
        from combat_effects import CombatEffect
        from field_combat import SelfHeal, Sentry
        from trial_combat import TrialCombat

        source = Sentry(5, 10, 11, .1, (), (1, 1), (), (0, 0, 0), spell=110, spell_critical_chance=200)
        npc = SimpleNamespace(sentry=source, fight_experience=0)
        mods = {(0, 22): 10, (0, 13): 5, (1, 38): 2500, (1, 67): -5000, (1, 20): 5000}
        rows = {205: ("", "", "", "2"), 204: ("", "", "1", "3", "-30"), 203: ("",) * 16 + ("1",)}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(row=lambda k: SimpleNamespace(cells=rows[t])))
        combat = SimpleNamespace(manager=manager, levels={5: SimpleNamespace(spell_factor=25)},
                                 effects_by_group={1: CombatEffect(1, 1, 1, mods)},
                                 spell_noncritical=TrialCombat.spell_noncritical,
                                 critical_draw=Mock(side_effect=(299, 300)))
        pulse = SelfHeal(0, 100, 80, 100, True)
        # Luck saturates at 120. (120 + 120) * .8 * 1.25 * .5 = 120.
        self.assertEqual(pulse.amount(combat, npc, {1: (1, 101)}, 19, 100), (120 * 2 - 30) * 2)
        self.assertEqual(pulse.amount(combat, npc, {1: (1, 101)}, 19, 100), (120 - 30) * 2)

    def test_periodic_recovery_refresh_and_replacement_own_separate_clocks(self):
        from combat_effects import SelfState
        from trial_combat import Crystal

        low = SelfState(71, 30, 5, 1, percent=True)
        high = SelfState(72, 30, 5, 3, percent=True, on_delete=low)
        npc = Crystal((0, 0, 0), 0, 10019)
        npc.health = 1000
        npc.add_self_state(None, high, 100)
        npc.poll_recovery(130)
        self.assertEqual((npc.health, set(npc.effects)), (2800, {71}))
        npc.add_self_state(None, high, 131)
        self.assertEqual(set(npc.effects), {72})
        self.assertFalse(npc.poll_recovery(135))
        self.assertTrue(npc.poll_recovery(136))
        self.assertEqual(npc.health, 3100)
        # Reusing both serial and expiry does not trigger the old deletion callback.
        serial, until = npc.effects[72]
        npc.effects[72] = (serial, until)
        self.assertFalse(npc.poll_recovery(150))
        self.assertEqual((set(npc.effects), npc.recoveries), ({72}, {}))

    def test_recovery_rejects_a_different_script_and_nonperiodic_substates(self):
        from combat_effects import SelfState
        rows = {149: {9: ("9", "0", "s_delboss")}, 204: {}, 205: {}}
        for tier in range(1, 4):
            group = [""] * 25
            group[3], group[6], group[7], group[13], group[17] = str(tier), "3386", str(tier), "1", "9"
            rows[205][3385 + tier] = group
            child = ["0"] * 34
            child[2], child[10], child[12], child[13] = "30", "5", "1", str(tier)
            rows[204][tier] = child
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        high = SelfState.recovery_chain(manager, 3388)
        self.assertEqual(high.on_delete.on_delete.recovered(10399), 103)
        rows[204][2][10] = "0"
        with self.assertRaisesRegex(ValueError, "periodic recovery"):
            SelfState.recovery_chain(manager, 3388)
        rows[149][9] = ("9", "0", "other")
        with self.assertRaisesRegex(ValueError, "recovery family"):
            SelfState.recovery_chain(manager, 3388)

    def test_health_ratio_above_a_million_uses_whole_percent_units(self):
        from trial_combat import Crystal
        npc = Crystal((0, 0, 0), 0, 1000099)
        self.assertEqual(npc.health_ratio(10000), 1)
        self.assertEqual(npc.health_ratio(9999), 0)
        npc.max_health = 999999
        self.assertEqual(npc.health_ratio(9999), 0)


class ManaCostTests(unittest.TestCase):
    def cost(self, amount, *, flat=0, first=0, second=0, resource=8):
        from trial_combat import TrialCombat
        effect = SimpleNamespace(modifiers={(0, 31): flat, (1, 31): first, (1, 65): second})
        combat = SimpleNamespace(effects_by_group={7: effect})
        skill = SimpleNamespace(resource=resource, cost=amount, mana_percent=0)
        return TrialCombat.resource_cost(combat, None, skill, (7,))

    def test_first_product_rounds_to_single_precision_before_truncation(self):
        self.assertEqual(self.cost(90, first=3000), 116)
        self.assertEqual(self.cost(70, flat=10, first=5000, second=2500), 150)
        self.assertEqual(self.cost(70, first=5000, second=-10000), 1)

    def test_costs_of_zero_one_and_other_resources_are_unchanged(self):
        for amount in (0, 1):
            self.assertEqual(self.cost(amount, flat=30, first=5000), amount)
        self.assertEqual(self.cost(20, flat=20, first=10000, resource=9), 20)


class NpcStaminaTests(unittest.TestCase):
    def test_method_stamina_cost_is_fixed_or_percentage_truncated(self):
        from skill_catalog import SkillMethod
        for value, expected in (("", 0), ("20", 20), ("-15", 28)):
            method = SkillMethod(1, ("",) * 37 + (value,), ())
            self.assertEqual(method.stamina_cost(188), expected)

    def test_primary_cost_uses_signed_product_without_guard_multiplier(self):
        from trial_combat import CombatLevel
        level = CombatLevel(250, 4, 1, 11, 3)
        self.assertEqual(level.impact_cost(0, 1710000, 3400), 1)
        self.assertEqual(level.impact_cost(17184, 1710000, 3400), 34)
        self.assertEqual(level.impact_cost(17185, 1710000, 3400), 35)
        self.assertEqual(level.guard_cost(17185, 1710000, 3400), 137)
        self.assertEqual(level.impact_cost(1000000, 1710000, 3400), -519)

    def test_primary_amount_survives_a_second_shield_charge(self):
        balance = ShieldBalance(10)
        self.assertIsNone(balance.primary_damage)
        self.assertEqual(balance.absorb_primary(8), 0)
        self.assertEqual(balance.absorb(40), 38)
        self.assertEqual(balance.primary_damage, 0)
        self.assertEqual(balance.absorbed, [8, 2])


class ShieldTests(unittest.TestCase):
    def test_exact_absorption_keeps_the_state_but_cannot_absorb_again(self):
        shield = ShieldBalance(100)
        self.assertEqual([shield.absorb(x) for x in (40, 0, 60, 5)], [0, 0, 0, 5])
        self.assertEqual(shield.absorbed, [40, 60])
        self.assertEqual(shield.remaining, 0)
        self.assertFalse(shield.broken)

    def test_overflow_on_an_extra_hit_only_breaks_once(self):
        shield = ShieldBalance(245)
        self.assertEqual([shield.absorb(x) for x in (170, 400, 20)], [0, 325, 20])
        self.assertEqual(shield.absorbed, [170, 75])
        self.assertEqual(shield.remaining, 0)
        self.assertTrue(shield.broken)


class LossTimerTests(unittest.TestCase):
    def test_countdown_reduction_uses_whole_elapsed_seconds(self):
        from combat_effects import AreaCountdown, CountdownReduction

        rule = AreaCountdown(952, 4023, 60, VitalLoss(60, 80, 0, 0, True, False))
        reduction = CountdownReduction(rule, 5, 4024, ())
        for deadline, result in ((99, None), (100, None), (100.04, 0), (105, 0), (105.04, 1),
                                 (106, 1), (159.96, 55), (160, 55), (160.04, None), (float("inf"), None)):
            with self.subTest(deadline=deadline):
                self.assertEqual(reduction.remaining(deadline, 100), result)

    def test_contact_excludes_a_modifier_on_its_final_tick(self):
        from combat_effects import live_effects

        # Script callback at frame 2, hit 16 frames later, ten-second state.
        expiry = 100 + .04 + .04 + 16 * .04 + 10
        frame = 100 + 268 * .04
        self.assertGreater(expiry, frame)
        active = {36705: (1, expiry), 3771: (2, frame + .04)}
        self.assertEqual(live_effects(active, frame - .04), active)
        self.assertEqual(live_effects(active, frame), {3771: active[3771]})
        self.assertEqual(live_effects(active, frame + .04), {})
        self.assertIn(36705, active)  # The pulse timer still owns removal.

    def test_resource_only_pulses_and_single_precision(self):
        child = [""] * 32
        child[10], child[12], child[14] = "3", "1", "-5"
        loss = VitalLoss.read(None, child)
        self.assertEqual(loss.amounts(251, 199, 350), (0, 9, 0))
        self.assertEqual(loss.amounts(0, 41943039, 0), (0, 2097152, 0))
        child[14], child[16] = "", "-5"
        self.assertEqual(VitalLoss.read(None, child).amounts(300, 200, 139), (0, 0, 6))
        child[12] = "0"
        self.assertEqual(VitalLoss.read(None, child).amounts(300, 200, 139), (0, 0, 5))
        for i, value in ((13, "1"), (14, "1"), (15, "-1"), (16, "0"), (16, "5"), (10, "0")):
            old, child[i] = child[i], value
            with self.subTest(i=i, value=value), self.assertRaises(ValueError):
                VitalLoss.read(None, child)
            child[i] = old

    def test_expiry_handoff_waits_for_last_pulse_and_respects_shortened_duration(self):
        pulse = VitalLoss(2, 800, 0, 0, False, False)
        tail = ((8, 2), VitalLoss(0, 1500, 0, 0, False, False))
        for end, expected in ((108, pulse), (107.5, None)):
            with self.subTest(end=end):
                timer = LossTimer(pulse, (1, end), 106, expiry=tail)
                timer.schedule(108)
                self.assertEqual((timer.due, timer.loss, timer.expiry), (end, expected, tail))
                self.assertIsNone(next_loss({7: timer}, {7: timer.entry}, end - .01))
                self.assertEqual(next_loss({7: timer}, {7: timer.entry}, end), (7, timer))
                self.assertIsNone(next_loss({7: timer}, {}, end))

    def test_serial_reuse_does_not_transfer_a_clock(self):
        loss = VitalLoss(2, 100, 0, 0, False, False)
        old = (1, 200)
        replacement = tuple(list(old))
        timers = {7: LossTimer(loss, old, 102)}
        self.assertIsNone(next_loss(timers, {7: replacement}, 102))
        self.assertFalse(timers)

    def test_already_triggered_loss_does_not_require_an_active_icon(self):
        loss = VitalLoss(0, 100, 0, 0, True, False)
        waiting = LossTimer(loss, None, 102)
        timers = {7: waiting}
        self.assertIsNone(next_loss(timers, {}, 101.99))
        self.assertEqual(next_loss(timers, {}, 102), (7, waiting))
        self.assertEqual(next_loss(timers, {}, 105), (7, waiting))

    def test_earliest_due_first_and_no_tick_past_expiry(self):
        loss = VitalLoss(2, 100, 0, 0, False, False)
        entries = {10: (1, 103), 20: (2, 102), 30: (3, 101.999)}
        timers = {k: LossTimer(loss, entry, 103 if k == 10 else 102) for k, entry in entries.items()}
        self.assertIsNone(next_loss(timers, entries, 101.99))
        self.assertNotIn(30, timers)
        group, first = next_loss(timers, entries, 110)
        self.assertEqual(group, 20)
        self.assertIs(first, timers[20])
        first.due += loss.interval
        self.assertEqual(next_loss(timers, entries, 110), (10, timers[10]))
        self.assertNotIn(20, timers)


class HitStateTests(unittest.TestCase):
    def test_percent_draw_is_inclusive_and_nonpositive_threshold_does_not_draw(self):
        draw = Mock()
        self.assertFalse(HitState(302, -1, 2).applies(draw))
        self.assertTrue(HitState(302, 0, 2).applies(draw))
        draw.assert_not_called()
        for threshold in (1, 30, 50, 99, 100):
            state = HitState(302, threshold, 2)
            passed = [n for n in range(100) if state.applies(lambda limit: n)]
            self.assertEqual(passed, list(range(min(100, threshold + 1))))

    def test_collision_control_uses_direct_duration_without_a_probability_draw(self):
        base, child, group = (["0"] * 32 for _ in range(3))
        base[7:9] = ["1", "1"]
        child[2:4] = ["6", "5"]
        group[3] = "16481"
        rows = {203: {5: base}, 204: {16481: child}, 205: {3484: group}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        draw = Mock()
        event = ("40118", "2", "20024", "0", "2", "3484")
        for duration in ("", "0", "6"):
            state = HitState.collision(manager, (*event, duration))
            self.assertEqual((state.group, state.seconds), (3484, 6))
            self.assertTrue(state.controls and state.applies(draw))
        draw.assert_not_called()
        with self.assertRaisesRegex(ValueError, "collision duration"):
            HitState.collision(manager, (*event, "3"))

    def test_npc_talent_placeholder_preserves_other_hit_slots_and_raw_method(self):
        from skill_catalog import SkillMethod
        slots = ("-10836", "100", "1", "12", "50", "2", "-19999", "20", "4", "-50001", "100", "1")
        raw = SkillMethod(7, ("",) * 19 + slots + ("360",), ())
        resolved = raw.ordinary_hit_slots()
        self.assertEqual(resolved.row[19:], ("0",) * 3 + slots[3:6] + ("0",) * 3 + slots[9:] + ("360",))
        self.assertEqual(raw.row[19:31], slots)
        self.assertIs(resolved.ordinary_hit_slots(), resolved)

    def test_slot_order_and_incomplete_data(self):
        from skill_catalog import SkillCatalog
        base, child, group = (["0"] * 32 for _ in range(3))
        base[7:9] = ["1", "1"]
        child[2:4] = ["2", "1401"]
        group[3] = "1002"
        rows = {203: {1401: base}, 204: {1002: child}, 205: {g: group for g in (1, 2, 3, 4)}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        catalog = SkillCatalog(manager)
        method = SimpleNamespace(key=1, row=["0"] * 31)
        method.row[19:31] = "4 100 0 3 70 0 2 40 0 1 5 0".split()
        self.assertEqual([(s.group, s.chance) for s in catalog.hit_states(method)],
                         [(4, 100), (3, 70), (2, 40), (1, 5)])
        method.row[22:25] = ["0"] * 3
        self.assertEqual([s.group for s in catalog.hit_states(method)], [4, 2, 1])
        for fields in ("2 10 1", "-50001 50 0", "404 10 0"):
            method.row[22:25] = fields.split()
            with self.assertRaises(ValueError):
                catalog.hit_states(method)
        child[13] = "-100"
        with self.assertRaises(ValueError):
            HitState.read(manager, 1, 100, 0)

    def test_instant_loss_can_follow_a_separate_direct_hit(self):
        from skill_catalog import SkillCatalog, SkillMethod
        group, child = (["0"] * 32 for _ in range(2))
        group[3:5] = "2", "-1"
        child[2], child[12], child[13] = "-2", "1", "-5"
        rows = {205: {1: group}, 204: {2: child}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        catalog = SkillCatalog(manager)
        row = ["0"] * 35
        row[19:21] = "1", "100"
        state, = catalog.hit_states(SkillMethod(1, tuple(row), ()))
        self.assertFalse(state.controls)
        self.assertEqual(state.instant.amounts(199, 0, 0), (9, 0, 0))
        row[32] = "100"
        mixed = SkillMethod(2, tuple(row), ())
        self.assertEqual(catalog.hit_states(mixed), (state,))
        self.assertEqual(mixed.damage_terms(), (0, 100, 0, 0))
        self.assertTrue(HitState.read(manager, 1, 5, 0).applies(lambda n: 5))
        self.assertFalse(HitState.read(manager, 1, 5, 0).applies(lambda n: 6))
        row[32], row[22:24] = "0", ("1", "100")
        with self.assertRaisesRegex(ValueError, "mixed instantaneous"):
            catalog.hit_states(SkillMethod(3, tuple(row), ()))
        for slot, value in ((14, "-1"), (13, "5"), (10, "1")):
            old, child[slot] = child[slot], value
            with self.assertRaises(ValueError):
                HitState.read(manager, 1, 100, 0)
            child[slot] = old

    def test_category_five_instant_and_inert_target_mark(self):
        family, child = ([""] * 32 for _ in range(2))
        family[3:5], family[21:23] = ("2", "5"), ("1", "1")
        child[2], child[12], child[13] = "-2", "1", "-200"
        rows = {205: {1: family}, 204: {2: child}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        state = HitState.read(manager, 1, 100, 0)
        self.assertFalse(state.controls)
        self.assertIsNone(state.attributes)
        self.assertEqual(state.instant.amounts(199, 0, 0), (398, 0, 0))
        for row, index, value in ((child, 12, "0"), (child, 14, "-1"), (family, 21, "2"), (family, 4, "6")):
            old, row[index] = row[index], value
            with self.subTest(index=index), self.assertRaises(ValueError):
                HitState.read(manager, 1, 100, 0)
            row[index] = old
        family[4], child[2], child[12], child[13] = "-1", "5", "", ""
        state = HitState.read(manager, 1, 100, 0)
        self.assertEqual(state.seconds, 5)
        self.assertFalse(state.controls or state.instant or state.attributes.first.modifiers)
        for row, index in ((child, 13), (family, 20), (family, 21), (family, 22), (family, 23)):
            old, row[index] = row[index], "2"
            with self.subTest(index=index), self.assertRaises(ValueError):
                HitState.read(manager, 1, 100, 0)
            row[index] = old

    def test_control_and_tooltip_timer_are_order_independent(self):
        base, freeze, timer, family = ([""] * 36 for _ in range(4))
        base[7], base[8], base[31] = "1", "1", "1"
        freeze[2:4] = ["0", "1439"]
        timer[2], timer[6], timer[7] = "15", "，持续15秒", "comment"
        rows = {203: {1439: base}, 204: {3221: freeze, 15: timer}, 205: {2815: family}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        for order in ("3221*15", "15*3221"):
            family[3] = order
            state = HitState.read(manager, 2815, 100, 0)
            self.assertTrue(state.controls)
            self.assertEqual(state.seconds, 15)
            for index in (3, 4, 5, 8, 13, 18):
                timer[index] = "1"
                with self.subTest(order=order, index=index), self.assertRaises(ValueError):
                    HitState.read(manager, 2815, 100, 0)
                timer[index] = ""
            freeze[2] = "5"
            with self.assertRaises(ValueError):
                HitState.read(manager, 2815, 100, 0)
            freeze[2] = "0"

    def test_untimed_freeze_shares_the_loss_timer_in_either_slot(self):
        base, loss, freeze, family = ([""] * 32 for _ in range(4))
        base[6:10] = ["1"] * 4
        base[31] = "1"
        loss[2] = "10"
        loss[10:15] = ["1", "0", "1", "-10", "-10"]
        freeze[2:4] = ["0", "26"]
        family[4] = "9"
        rows = {203: {26: base}, 204: {1: loss, 2: freeze}, 205: {3: family}}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        for order in ("1*2", "2*1"):
            family[3] = order
            state = HitState.read(manager, 3, 100, 0)
            self.assertEqual(state.seconds, 10)
            self.assertTrue(state.controls)
            self.assertEqual(state.attributes.first.loss, VitalLoss(1, 10, 10, 0, True, True))
        # Independent clocks, extra payloads and unsupported traits must
        # never be silently merged into a single tick source.
        for row, column, value in ((freeze, 2, "5"), (freeze, 13, "-1"), (loss, 3, "26"), (base, 17, "-1")):
            old, row[column] = row[column], value
            with self.assertRaises(ValueError):
                HitState.read(manager, 3, 100, 0)
            row[column] = old

    def test_timed_attribute_chain_rejects_cycles_or_unrelated_effects(self):
        rows = {t: {k: [""] * 32 for k in (11, 12, 13)} for t in (204, 205)}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        for k in (11, 12, 13):
            rows[205][k][3:7] = [str(k), "4", "", "11"]
            rows[205][k][16] = str(k + 1) if k < 13 else ""
            rows[204][k][2] = str(k - 10)
            rows[204][k][8] = f"0*29*-{k}"
        stack = HitState.read(manager, 11, 10, 0).attributes
        second = stack.on_expiry[11]
        last = second.on_expiry[12]
        self.assertEqual((second.first.duration, last.first.duration), (2, 3))
        self.assertEqual(last.first.modifiers, {(0, 29): -13})
        self.assertFalse(last.on_expiry)
        for t, k, column, bad in ((205, 13, 16, "12"), (205, 12, 16, "12"), (205, 13, 6, "14"),
                                  (205, 12, 4, "1"), (204, 12, 8, "0*15*-100"), (204, 13, 2, "0"),
                                  (204, 12, 13, "-300"), (205, 11, 17, "1")):
            row = rows[t][k]
            old, row[column] = row[column], bad
            with self.subTest(t=t, k=k, column=column), self.assertRaises(ValueError):
                HitState.read(manager, 11, 10, 0)
            row[column] = old

    def test_hidden_damage_taken_stack_is_a_timed_replacement(self):
        from combat_effects import AttributeStack
        rows = {t: {k: [""] * 32 for k in (11, 12)} for t in (204, 205)}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        for k, strength in ((11, 1250), (12, 2500)):
            rows[205][k][3:8] = [str(k), "-1", "", "11", str(k - 10)]
            rows[205][k][13] = "1"
            rows[204][k][2] = "1"
            rows[204][k][8] = f"1*36*{strength}"
        rows[205][11][14:16] = ["11*12", "12*12"]
        stack = AttributeStack.read(manager, 11, timed_end=True)
        self.assertEqual(stack.first.modifiers, {(1, 36): 1250})
        for current in (11, 12):
            effect, previous = stack.select(manager, {current: (7, 101)}, 100)
            self.assertEqual((effect.group, effect.modifiers, previous), (12, {(1, 36): 2500}, (current,)))
            self.assertEqual(stack.select(manager, {current: (7, 101)}, 101), (stack.first, (current,)))
        for table, col, bad in ((205, 6, "23"), (205, 14, "12"), (205, 20, "1"), (204, 13, "-100"),
                                (204, 8, "1*36*500*1*28*100"), (204, 8, "1*28*500")):
            layer = rows[table][12]
            old, layer[col] = layer[col], bad
            with self.subTest(table=table, col=col, bad=bad), self.assertRaises(ValueError):
                AttributeStack.read(manager, 11, timed_end=True)
            layer[col] = old

    def test_attribute_tiers_use_live_state_and_keep_unrelated_groups(self):
        from combat_effects import AttributeStack
        rows = {t: {k: [""] * 32 for k in (1, 2, 3)} for t in (204, 205)}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(
            row=lambda k: SimpleNamespace(cells=tuple(rows[t][k]))))
        for k in (1, 2, 3):
            rows[205][k][3:8] = [str(k), "4", "", "7", str(k)]
            rows[205][k][13] = "1"
            rows[204][k][2] = "5"
            rows[204][k][8] = f"1*15*{-1000 * k}"
        root = rows[205][1]
        root[14:16] = ["1*2", "2*2"]
        root[18] = "1"  # counting offline does not alter the live layers
        stack = AttributeStack.read(manager, 1)
        active = {9999: (1, 100), 1: (2, 5), 2: (3, 10)}
        effect, replaced = stack.select(manager, active, 5)
        self.assertEqual((effect.group, effect.modifiers, replaced), (2, {(1, 15): -2000}, (1, 2)))
        self.assertEqual(stack.select(manager, active, 10), (stack.first, (1, 2)))
        self.assertEqual(len(active), 3)
        self.assertIsNone(stack.select(manager, {3: (1, 6)}, 5))
        self.assertEqual(stack.select(manager, {9999: (2, 15)}, 10), (stack.first, ()))
        for t, k, col, bad in ((205, 1, 14, "1*1"), (205, 1, 15, "2"), (205, 1, 13, "0"),
                               (205, 2, 5, "1"), (205, 2, 16, "3"), (205, 2, 17, "9"),
                               (205, 2, 18, "2"), (205, 2, 19, "1"), (204, 2, 2, "0"),
                               (204, 2, 8, "1*15*1*1*15*2"), (204, 2, 8, "1*999*1"), (204, 2, 10, "1")):
            with self.subTest(t=t, key=k, column=col, bad=bad):
                previous = rows[t][k][col]
                rows[t][k][col] = bad
                with self.assertRaises(ValueError):
                    HitState.read(manager, 1, 100, 0)
                rows[t][k][col] = previous

    def test_hostile_target_mask(self):
        from skill_catalog import SkillMethod
        for mask, player, pet in ((0, False, False), (0x38, False, True), (0x40, True, False), (0x48, True, True)):
            method = SkillMethod(1, (), (), mask)
            self.assertEqual(method.allows_hostile(player=True), player)
            self.assertEqual(method.allows_hostile(player=False), pet)


class PursuitTests(unittest.TestCase):
    def test_arrival_before_or_at_route_refresh(self):
        for distance, frames in ((.5, 2), (1.25, 5), (0, 1)):
            unit = SkillPursuit(PursuitSpec(.25, 5, end_on_arrival=True), (0, 0, 0), 10, 3)
            unit.advance(unit.due, lambda p: (distance, 1, 0))
            self.assertAlmostEqual(unit.due, 10 + (3 + frames) * .04)
            self.assertEqual(unit.advance(unit.due, lambda p: self.fail("retargeted after arrival")),
                             (distance, 1, 0))
            self.assertTrue(unit.arrived)


    def test_non_aligned_hits_do_not_reset_refresh_or_repeat_a_step(self):
        unit = SkillPursuit(PursuitSpec(.25, 3), (0, 0, 0), 10.01, 15)
        route = Mock(side_effect=[(2, 0, 0), None, (1.5, 0, 2)])
        start = unit.due
        for frame, position in ((0, (0, 0, 0)), (3, (.75, 0, 0)), (3, (.75, 0, 0)),
                                (5, (1.25, 0, 0)), (6, (1.5, 0, 0)), (8, (1.5, 0, .5))):
            self.assertEqual(unit.advance(start + frame * .04, route), position)
        self.assertEqual(route.call_count, 3)
        self.assertAlmostEqual(unit.due, start + .36)

    def test_arrival_allows_a_new_route(self):
        unit = SkillPursuit(PursuitSpec(1, 2), (0, 0, 0), 0, 0)
        route = Mock(side_effect=[(1, 0, 0), (1, 0, 0), (1, 0, 3)])
        for position in ((0, 0, 0), (1, 0, 0), (1, 0, 0)):
            self.assertEqual(unit.advance(unit.due, route), position)
        self.assertEqual(unit.advance(.2, route), (1, 0, 1))
        with self.assertRaises(ValueError):
            unit.advance(.28, route)

    def test_invalid_controller(self):
        for speed, interval in ((0, 1), (float("nan"), 1), (.1, 0)):
            with self.assertRaises(ValueError):
                PursuitSpec(speed, interval)


class FlightTests(unittest.TestCase):
    def test_saved_route_keeps_probe_age_and_horizontal_speed_around_bends(self):
        origin, corner, target = (0, 0, 0), (3, 9, 0), (3, 9, 4)
        route = (origin, corner, corner, target)
        ray = FlightSpec(1, None, 20, False, routed=True)
        samples = [(0, origin), (2, (2, 6, 0)), (4, (3, 9, 1)), (6, (3, 9, 3))]
        self.assertEqual(list(ray.checkpoints(origin, target, 2, route=route, terminal=True)),
                         samples + [(7, target)])
        self.assertEqual(list(ray.checkpoints(origin, target, 7, route=route)), [(0, origin)])
        short = replace(ray, lifetime=4)
        self.assertEqual(list(short.checkpoints(origin, target, 2, route=route)), samples[:3])
        for invalid in (None, (), (origin, corner), (corner, target)):
            with self.assertRaises(ValueError):
                list(ray.checkpoints(origin, target, 2, route=invalid))
        for option in (dict(interval=1), dict(grounded=True), dict(saved_refresh=1)):
            with self.assertRaises(ValueError):
                replace(ray, **option)

    def test_ground_ray_uses_horizontal_route_and_no_short_flight_snap(self):
        start, end = (0, 1, 0), (5, 11, 0)
        ray = FlightSpec(1, None, 20, False, grounded=True)
        self.assertEqual(list(ray.checkpoints(start, end, 2, terminal=True)),
                         [(0, start), (2, (2, 5, 0)), (4, (4, 9, 0)), (5, end)])
        short = FlightSpec(1, None, 2, False, grounded=True)
        self.assertEqual(list(short.checkpoints(start, end, 2, terminal=True)),
                         [(0, start), (2, (2, 5, 0)), (2, (2, 5, 0))])
        with self.assertRaises(ValueError):
            FlightSpec(1, 1, 10, False, grounded=True)

    def test_fixed_flight_samples_start_and_intervals_without_inventing_a_final_hit(self):
        spec = FlightSpec(1, None, 100, False)
        samples = list(spec.checkpoints((1, 2, 3), (11, 2, 3), 3))
        self.assertEqual(samples, [(0, (1, 2, 3)), (3, (4, 2, 3)), (6, (7, 2, 3)), (9, (10, 2, 3))])
        self.assertEqual(list(spec.checkpoints((1, 2, 3), (1.5, 2, 3), 1)), [(0, (1, 2, 3))])
        short = FlightSpec(1, None, 4, False)
        self.assertEqual(list(short.checkpoints((0, 0, 0), (0, 0, 12), 2)),
                         [(0, (0, 0, 0)), (2, (0, 0, 2)), (4, (0, 0, 3))])
        for interval, life, redirect in ((0, 30, False), (None, -1, False), (None, 10, True)):
            with self.assertRaises(ValueError):
                FlightSpec(1, interval, life, redirect)
        with self.assertRaises(ValueError):
            list(spec.checkpoints((1, 2, 3), (3, 2, 1), 0))

    def test_fixed_flight_explicit_end_trigger_shares_the_timeout_frame(self):
        start, end = (0, 0, 0), (0, 0, 10)
        samples = FlightSpec(1, None, 20, False).checkpoints(start, end, 3, terminal=True)
        self.assertEqual(list(samples)[-2:], [(9, (0, 0, 9)), (10, end)])
        samples = FlightSpec(1, None, 4, False).checkpoints(start, end, 2, terminal=True)
        self.assertEqual(list(samples)[-2:], [(4, (0, 0, 3)), (4, (0, 0, 3))])

    def launch(self, end, *, redirect=False, lifetime=-1, interval=3):
        return FlightSpec(1, interval, lifetime, redirect).start((0, 0, 0), end, epoch=11, frame=7)

    def test_short_leg_boundary_and_unlimited_lifetime(self):
        from resident_world_clock import LOGIC_STEP_MS
        for distance, ticks in ((0, 1), (1.99, 1), (2, 2), (2.1, 2), (35, 35)):
            target = (0, distance, 0)
            shot = self.launch(target)
            for i in range(1, ticks + 1):
                self.assertEqual(shot.due, 11 + (7 + i) * (LOGIC_STEP_MS / 1000))
                self.assertEqual(shot.advance(target), i == ticks)
            self.assertEqual(shot.position, shot.destination)

    def test_last_step_refresh_respects_controller(self):
        for redirect in (True, False):
            shot = self.launch((2, 0, 0), redirect=redirect, interval=2)
            self.assertFalse(shot.advance((2, 0, 0)))
            self.assertTrue(shot.pending)
            self.assertTrue(shot.advance((4, 0, 0)))
            self.assertEqual(shot.position[0], 4 if redirect else 2)

    def test_timeout_checks_last_position(self):
        shot = self.launch((3, 0, 4), lifetime=2)
        self.assertFalse(shot.advance((3, 0, 4)))
        self.assertTrue(shot.advance((3, 0, 4)))
        self.assertAlmostEqual(shot.position[0], .6)
        self.assertAlmostEqual(shot.position[2], .8)


class ProjectileTests(unittest.TestCase):
    def setUp(self):
        from skill_catalog import SkillCatalog

        unit = [""] * 28
        unit[2], unit[19] = "33", "1"
        method = [""] * 61
        method[1:3] = "7", "9*11"
        method[6], method[8] = "37", "32"
        method[10:13] = "20", "1", "1"
        self.rows = {
            196: {1: ("shot", "1", "7")},
            197: {7: method},
            198: {9: ("9", "0", "30010"), 11: ("11", "0", "20018", "25", "21", "0", "1", "2", "")},
            199: {}, 226: {21: unit}, 227: {33: ("33", "0", "20017", "0", "3000", "100")},
        }

        def table(t):
            return SimpleNamespace(by_key=self.rows[t],
                                   row=lambda k: SimpleNamespace(cells=tuple(self.rows[t][k])))
        self.catalog = SkillCatalog(SimpleNamespace(table=table))

    def test_only_npc_methods_skip_player_talisman_and_cleanse_source_binding(self):
        from skill_catalog import SkillCatalog

        self.rows[208] = {50: ("50", "binding", "11*12*13")}
        self.rows[197][7][2] = "9*10*11"
        self.rows[198][9] = ("9", "0", "20006", "0", "0", "1", "50", "0", "")
        self.rows[198][10] = ("10", "0", "20013", "4", "1", "0", "0", "0", "")
        self.rows[198][11] = ("11", "0", "10001", "5", "1", "8", "0", "30", "")
        with self.assertRaisesRegex(ValueError, "area trigger"):
            self.catalog.area(196, 1, .25)
        stage = self.catalog._area(self.catalog[196, 1], 0, .25, allow_locked=True, npc_control=True)
        self.assertEqual(stage.timing.releases, (0, .2))
        remove, contact = stage.events
        self.assertTrue(remove.non_contact)
        self.assertFalse(contact.non_contact)
        self.assertEqual(remove.dispel.groups, {11, 12, 13})
        self.rows[198][9] = ("9", "0", "20006", "0", "1", "1", "50", "0", "")
        catalog = SkillCatalog(self.catalog.manager)
        with self.assertRaisesRegex(ValueError, "area trigger"):
            catalog._area(catalog[196, 1], 0, .25, allow_locked=True, npc_control=True)

    def test_second_bank_timing_and_minimum_step(self):
        from resident_world_clock import LOGIC_STEP_MS
        step = LOGIC_STEP_MS / 1000
        action = self.catalog.projectile(196, 1, .25)
        self.assertEqual((action.reach, action.radius, action.flags), (5, 25, 32))
        self.assertEqual(action.timing.releases, (25 * step,))
        self.assertEqual(action.travel_delay(0), step)
        self.assertEqual(action.travel_delay(4.75), 15 * step)
        self.assertEqual(action.timing.start(0).ready_at, 37 * step)

    def test_locked_projectile_checks_one_target_even_with_a_larger_cap(self):
        method = self.rows[197][7]
        method[11] = "10"
        self.assertEqual(self.catalog.projectile(196, 1, .25).timing.releases, (1.0,))
        for cap, repeat in (("0", "1"), ("10", "2")):
            method[11:13] = cap, repeat
            with self.subTest(cap=cap, repeat=repeat), self.assertRaises(ValueError):
                type(self.catalog)(self.catalog.manager).projectile(196, 1, .25)

    def set_npc_target(self, mode="1"):
        group = ["0"] * 24
        group[1], group[2], group[6], group[23] = "1", "7", "72", mode
        self.rows[196][1] = group

    def test_npc_volley_keeps_method_and_orders_independent_units(self):
        self.set_npc_target()
        self.rows[197][7][12] = "2"
        self.rows[198][9] = ("9", "0", "20018", "30", "21", "0", "1", "0", "")
        action = self.catalog.server_release(196, 1, .25)
        self.assertEqual(action.timing.releases, (1., 1.2))
        self.assertEqual([e[0] for e in action.method.events], ["9", "11"])
        first, second = (e.projectile for e in action.events)
        self.assertTrue(first.at_target)
        self.assertFalse(second.at_target)
        for shot, at in zip((first, second), action.timing.releases):
            self.assertIs(shot.method, action.method)
            self.assertEqual(shot.timing.releases, (at,))
        with self.assertRaisesRegex(ValueError, "original victim"):
            action.start(0)
        with self.assertRaises(ValueError):
            self.catalog.projectile(196, 1, .25)

    def test_npc_projectile_requires_target_and_known_siblings(self):
        self.set_npc_target()
        self.rows[198][9] = ("9", "0", "20013", "0", "1")
        shot = self.catalog.server_release(196, 1, .25)
        self.assertEqual(shot.timing.releases, (1.,))
        self.assertEqual(shot.method.events[0][2], "20013")
        with self.assertRaises(ValueError):
            self.catalog.projectile(196, 1, .25)
        self.rows[198][9] = ("9", "0", "20011", "0", "1")
        with self.assertRaisesRegex(ValueError, "delayed sibling"):
            type(self.catalog)(self.catalog.manager).server_release(196, 1, .25)
        self.set_npc_target("3")
        with self.assertRaisesRegex(ValueError, "delayed target"):
            type(self.catalog)(self.catalog.manager).server_release(196, 1, .25)

    def test_child_collision_does_not_run_parent_state_events(self):
        self.set_npc_target()
        state = ("9", "2", "20024", "0", "2", "26", "5", "0", "")
        self.rows[198][9] = state
        shot = self.catalog.server_release(196, 1, .25)
        self.assertEqual(shot.method.triggers(20024), (state,))
        self.assertEqual(shot.timing.releases, (1.,))
        for phase in ("0", "3", "4"):
            self.rows[198][9] = ("9", phase, *state[2:])
            with self.assertRaisesRegex(ValueError, "delayed sibling"):
                type(self.catalog)(self.catalog.manager).server_release(196, 1, .25)
        self.rows[198][9] = state
        self.rows[226][21][2] = "33*34"
        self.rows[227][34] = ("34", *state[1:])
        with self.assertRaisesRegex(ValueError, "delayed unit"):
            type(self.catalog)(self.catalog.manager).server_release(196, 1, .25)

    def test_npc_volley_rejects_an_unresolved_second_unit(self):
        self.set_npc_target()
        self.rows[198][9] = ("9", "0", "20018", "30", "22", "0", "1", "0", "")
        self.rows[226][22] = self.rows[226][21].copy()
        self.rows[226][22][2] = "33*34"
        self.rows[227][34] = ("34", "0", "20011", "0")
        with self.assertRaisesRegex(ValueError, "delayed unit"):
            self.catalog.server_release(196, 1, .25)

    def test_every_unit_uses_its_own_trigger_bank(self):
        from method_groups import UNIT_TABLES, method_unit
        for t in UNIT_TABLES:
            self.rows.setdefault(t, {})
            self.rows.setdefault(t + 1, {})
            self.rows[t][t] = ("unit", str(t), "33")
            unit, bank = method_unit(self.catalog.manager, t)
            self.assertEqual((unit[1], bank), (str(t), t + 1))
        with self.assertRaises(ValueError):
            method_unit(self.catalog.manager, 99999)

    def test_natural_sequence_keeps_preparation_and_recovery(self):
        from resident_world_clock import LOGIC_STEP_MS
        from skill_catalog import ProjectileStage
        step = LOGIC_STEP_MS / 1000
        self.rows[196][1] = ("shot", "1", "6*7*8")
        for key, length in ((6, "24"), (8, "8")):
            method = self.rows[197][7].copy()
            method[1], method[2], method[6] = str(key), "", length
            self.rows[197][key] = method
        sequence = self.catalog.sequence(196, 1, .25)
        with self.assertRaises(ValueError):
            sequence.start(100, locked=None)
        cast = sequence.start(100, locked=(5, 11))
        stage, = cast.stages
        self.assertIsInstance(stage, ProjectileStage)
        self.assertEqual(stage.action.slot, 1)
        self.assertEqual(stage.times.releases, (100 + 49 * step,))
        self.assertEqual(cast.ready_at, 100 + 69 * step)
        self.assertEqual(sequence.start(100, interval=5, locked=(5, 11)).ready_at, 105)

    def make_field(self):
        self.rows[198][11] = ("11", "0", "10002", "25", "21", "0", "1", "2", "")
        self.rows[197][7][11:13] = "3", "2"
        self.rows[226][21][3:5] = "0", "50"
        self.rows[227][33] = ("33", "1", "10001", "25", "1", "5", "0", "180", "")

    def test_stationary_terrain_flag_belongs_to_the_individual_npc_probe(self):
        self.make_field()
        events = self.rows[227]
        events[33] = (*events[33], "0", "0", "1")
        action = self.catalog.fields(196, 1, .25, npc_control=True)
        self.assertFalse(action.events[0].ignores_terrain)
        pulses = action.events[0].child.events
        self.assertEqual([(e.ignores_terrain, e.radius) for e in pulses], [(True, 1.25)] * 3)
        with self.assertRaises(ValueError):
            self.catalog.fields(196, 1, .25)
        for index, value in ((4, "0"), (8, "unexpected"), (9, "1"), (10, "1"), (11, "2")):
            old = events[33]
            events[33] = (*old[:index], value, *old[index+1:])
            with self.subTest(column=index), self.assertRaises(ValueError):
                self.catalog.fields(196, 1, .25, npc_control=True)
            events[33] = old

    def test_same_frame_fields_can_rescan_without_replaying_contacts(self):
        self.make_field()
        units, events = self.rows[226], self.rows[227]
        units[21][2] = "33*34"
        events[33] = ("33", "0", "10001", "1", "1", "5", "0", "180", "")
        events[34] = ("34", *events[33][1:], "0", "0", "1")
        cast = self.catalog.fields(196, 1, .25, npc_control=True).events[0].child.start(0)
        target = SimpleNamespace(position=(1, 0, 0), size=0, health=10, generation=1)
        contacts = []

        def accept(index, due, event, lock):
            contacts.append((index, event.ignores_terrain, lock))
            return True

        self.assertFalse(cast.advance(1, (0, 0, 0), 0, {1: target}, accept, single_event=True))
        self.assertEqual(cast.cursor, 1)
        self.assertTrue(cast.advance(1, (0, 0, 0), 0, {2: target}, accept, single_event=True))
        self.assertEqual(contacts, [(0, False, (1, 1)), (1, True, (2, 1))])

    def test_child_timing_and_targets_are_independent_of_parent(self):
        from resident_world_clock import LOGIC_STEP_MS
        self.make_field()
        action = self.catalog.fields(196, 1, .25)
        self.assertTrue(action.launches_fields)
        event, = action.events
        child = event.child
        self.assertEqual((child.limit, child.repeats), (3, 2))
        step = LOGIC_STEP_MS / 1000
        self.assertEqual(child.timing.releases, (0, 25 * step, 50 * step))
        self.assertEqual(action.start(0).times.ready_at, 37 * step)
        first = child.start(0)
        second = child.start(0)
        candidates = {1: SimpleNamespace(position=(1, 0, 0), size=0, health=10, generation=3)}
        accepted = []

        def accept(index, due, event, lock):
            accepted.append((index, lock))
            return True

        self.assertTrue(first.advance(100, (0, 0, 0), 0, candidates, accept))
        self.assertEqual(accepted, [(0, (1, 3)), (1, (1, 3))])
        self.assertFalse(second.counts)
        self.assertEqual(second.cursor, 0)

    def test_locked_unit_does_not_switch_generation_or_pick_a_bystander(self):
        self.make_field()
        self.rows[227][33] = ("33", "1", "10001", "25", "0", "5", "0", "180", "")
        child = self.catalog.fields(196, 1, .25).events[0].child
        with self.assertRaises(ValueError):
            child.start(0)
        cast = child.start(0, locked=(2, 3))
        candidates = {i: SimpleNamespace(position=(0, 0, 0), size=0, health=10, generation=3)
                      for i in (1, 2)}
        hits = []

        def accept(index, due, event, lock):
            hits.append((index, lock))
            return True

        self.assertFalse(cast.advance(0, (0, 0, 0), 0, candidates, accept))
        candidates[2].generation = 4
        self.assertTrue(cast.advance(5, (0, 0, 0), 0, candidates, accept))
        self.assertEqual(hits, [(0, (2, 3))])

    def make_collision_projectile(self, probe):
        self.set_npc_target()
        self.make_field()
        units, events = self.rows[226], self.rows[227]
        units[21][1:3] = "21", "33*34*35"
        units[21][20] = "1"
        units[22] = ["0"] * 28
        units[22][1:3] = "22", "36"
        units[22][10] = units[22][19] = "1"
        events[33] = ("33", "0", "10001", "0", probe, "40", "0", "180", "")
        events[34] = ("34", "2", "10011", "0", "2", "0", "0", "0", "")
        events[35] = ("35", "2", "20018", "0", "22", "0", "1", "2", "")
        events[36] = ("36", "0", "20017", "0", "2000", "10", "1", "3", "sys_bd")

    def test_collision_projectile_respects_the_probe_mode(self):
        for probe in ("0", "1"):
            self.make_collision_projectile(probe)
            field = self.catalog.fields(196, 1, .25).events[0].child
            shot = field.events[0].on_contact
            self.assertEqual(shot.radius, 2.5)
            self.assertTrue(shot.at_target and shot.follows_target)
            self.assertEqual(shot.timing.releases, (0,))
            candidates = {i: SimpleNamespace(position=(1, 0, 0), size=0, health=10, generation=1)
                          for i in (1, 2)}
            accepted = []
            cast = field.start(0, locked=(2, 1))
            self.assertTrue(cast.advance(0, (0, 0, 0), 0, candidates,
                                         lambda i, at, e, lock: accepted.append(lock) or True))
            self.assertEqual(accepted, [(2, 1)] if probe == "0" else [(1, 1), (2, 1)])

    def test_collision_projectile_rejects_other_redirects_and_unknown_payloads(self):
        for key, index, value in ((34, 4, "0"), (35, 1, "0"), (35, 7, "0"), (36, 3, "1"), (36, 9, "7")):
            self.make_collision_projectile("1")
            event = list(self.rows[227][key]) + ["0"]
            event[index] = value
            self.rows[227][key] = event
            with self.subTest(key=key, index=index), self.assertRaises(ValueError):
                self.catalog.fields(196, 1, .25)

    def test_collision_fields_keep_their_own_clocks_and_reject_cycles(self):
        self.make_field()
        units, events = self.rows[226], self.rows[227]
        units[21][1:3] = "21", "33*34*35"
        units[21][20] = "1"
        units[22], units[23] = list(units[21]), list(units[21])
        units[22][1:3], units[23][1:3] = ("22", "36*37"), ("23", "38")
        units[22][20] = units[23][20] = "0"
        events[33] = ("33", "0", "10001", "0", "1", "40", "0", "180", "")
        events[34] = ("34", "2", "10011", "0", "2", "0", "0", "0", "")
        events[35] = ("35", "2", "10002", "0", "22", "0", "1", "2", "")
        events[36] = ("36", "0", "10001", "27", "0", "20", "0", "90", "")
        events[37] = ("37", "0", "10002", "27", "23", "0", "1", "3", "")
        events[38] = ("38", "0", "10001", "0", "0", "20", "0", "180", "")
        selection = self.catalog.fields(196, 1, .25).events[0].child
        self.assertTrue(selection.nearby)
        probe = selection.events[0].on_contact
        self.assertTrue(probe.events[0].locked)
        self.assertEqual(probe.timing.releases, (1.08, 1.08))
        self.assertEqual(probe.events[1].child.timing.releases, (0,))
        units[23][2] = "38*37"
        with self.assertRaisesRegex(ValueError, "unsupported contact field"):
            self.catalog.fields(196, 1, .25)
        units[23][2], units[23][10] = "38", "1"
        with self.assertRaisesRegex(ValueError, "unsupported contact field"):
            self.catalog.fields(196, 1, .25)

    def test_untimed_resistance_needs_every_interrupt_and_exit(self):
        self.make_field()
        self.rows[196][1] = ("storm", "1", "6*7*8")
        self.rows[203] = {30: [""] * 29 + ["1"]}
        self.rows[204] = {40: ["resist", "40", "-1", "30"] + [""] * 10}
        self.rows[205] = {50: ["trait", "50", "", "40", "-1"] + [""] * 20}
        methods = self.rows[197]
        for key, events in ((6, "12*13"), (8, "14")):
            methods[key] = methods[7].copy()
            methods[key][1:3] = str(key), events
        methods[7][2] = "11*13"
        self.rows[198].update({
            12: ("12", "0", "20024", "0", "0", "50", "0", "0"),
            13: ("13", "5", "20006", "0", "0", "0", "50", "0"),
            14: ("14", "4", "20006", "0", "0", "0", "50", "0"),
        })

        def compile_sequence():
            return type(self.catalog)(self.catalog.manager).sequence(196, 1, .25, npc_control=True)

        stages = compile_sequence().stages
        self.assertEqual(stages[0][1].on_break, stages[1][1].on_break)
        self.assertEqual(stages[0][1].on_break, (stages[2][1].events[0].dispel,))
        with self.assertRaises(ValueError):
            self.catalog.sequence(196, 1, .25)
        for slot, events in ((6, "12"), (7, "11"), (8, "")):
            original = methods[slot][2]
            methods[slot][2] = events
            with self.assertRaises(ValueError):
                compile_sequence()
            methods[slot][2] = original
        self.rows[198][14] = ("14", "4", "20006", "0", "0", "0", "51", "0")
        with self.assertRaisesRegex(ValueError, "sequence cleanup"):
            compile_sequence()

    def test_pending_fixed_wake_precedes_method_timeout(self):
        from skill_catalog import SkillMethod

        def fixed(at):
            return ("11", "0", "10002", str(at), "21", "0", "1", "2", "")

        row = tuple(self.rows[197][7])
        method = SkillMethod(7, row, (fixed(25), fixed(60), fixed(60), ("12", "0", "30010")))
        scheduled = method.scheduled()
        self.assertEqual((method.frames, scheduled.frames, scheduled.row[6]), (37, 60, "37"))
        self.assertIs(scheduled.scheduled(), scheduled)
        for frames in ((37, 60), (60, 61), (60, 25)):
            with self.assertRaisesRegex(ValueError, "unreachable fixed"):
                SkillMethod(7, row, tuple(map(fixed, frames))).scheduled()
        interval = ("13", "1", "10002", "10", "21", "0", "1", "2", "")
        self.assertEqual(SkillMethod(7, row, (interval, fixed(60))).scheduled().frames, 37)

    def test_npc_expiry_uses_lifetime_and_requires_independent_terminal_area(self):
        self.make_field()
        units, events = self.rows[226], self.rows[227]
        units[21][1:3] = "21", "33*34"
        units[22] = list(units[21])
        units[22][1:3] = "22", "35"
        events[33] = ("33", "0", "10001", "10", "0", "5", "0", "180", "")
        events[35] = ("35", "0", "10001", "0", "1", "8", "0", "180", "")
        for phase in ("3", "4"):
            events[34] = ("34", phase, "10002", "30", "22", "0", "1", "0", "")
            with self.assertRaises(ValueError):
                self.catalog.fields(196, 1, .25)
            timer = self.catalog.fields(196, 1, .25, npc_control=True).events[0].child
            self.assertEqual(timer.timing.releases, (.4, 2.0))
            blast = timer.events[1].child
            self.assertTrue(blast.nearby)
            self.assertEqual((blast.timing.releases, blast.events[0].radius), ((0,), 2.0))
        units[22][12] = "1"
        with self.assertRaisesRegex(ValueError, "expiry unit"):
            self.catalog.fields(196, 1, .25, npc_control=True)
        events[34] = ("34", "4", "10002", "30", "21", "0", "1", "0", "")
        with self.assertRaisesRegex(ValueError, "expiry unit"):
            self.catalog.fields(196, 1, .25, npc_control=True)

    def test_attached_expiry_keeps_timer_and_area_bound_to_one_target(self):
        self.make_field()
        timer = self.rows[226][21]
        timer[10], timer[17], timer[19] = "1", "1", "1"
        area = self.rows[226][22] = list(timer)
        area[2], area[17] = "34", "0"
        self.rows[227][33] = ("33", "4", "10002", "0", "22", "0", "1", "1", "")
        self.rows[227][34] = ("34", "0", "10001", "0", "1", "15", "0", "180", "")
        attack = self.catalog.fields(196, 1, .25, npc_control=True)
        self.assertEqual(attack.timing.releases, (1,))
        attached = attack.events[0].child
        self.assertTrue(attached.nearby)
        self.assertEqual(attached.timing.releases, (2,))
        self.assertEqual(attached.events[0].radius, 3.75)
        area[19] = "0"
        with self.assertRaisesRegex(ValueError, "attached area"):
            self.catalog.fields(196, 1, .25, npc_control=True)
        timer[12] = "1"
        with self.assertRaisesRegex(ValueError, "attached timer"):
            self.catalog.fields(196, 1, .25, npc_control=True)

    def test_bound_field_uses_remaining_method_time(self):
        self.make_field()
        unit = self.rows[226][21]
        unit[12] = "1"
        self.rows[197][7][6] = "50"
        child = self.catalog.fields(196, 1, .25).events[0].child
        self.assertTrue(child.bound_to_method)
        self.assertEqual(child.timing.releases, (0,))
        self.assertEqual(child.timing.duration, 1)
        self.rows[197][7][6] = "51"
        from skill_catalog import SkillCatalog
        fresh = SkillCatalog(self.catalog.manager)
        self.assertEqual(fresh.fields(196, 1, .25).events[0].child.timing.releases, (0, 1))
        unit[12] = "2"
        with self.assertRaises(ValueError):
            self.catalog.fields(196, 1, .25)

    def test_flight_needs_a_complete_event_set(self):
        self.make_field()
        self.rows[198][11] = ("11", "0", "10002", "25", "21", "0", "1", "1", "")
        unit = self.rows[226][21]
        unit[2], unit[3], unit[8], unit[22] = "33*34", "2", ".25", "1"
        self.rows[227][34] = ("34", "1", "10004", "3", "0")
        self.rows[227][33] = ("33", "4", "10001", "0", "1", "5", "0", "180")
        child = self.catalog.fields(196, 1, .25).events[0].child
        self.assertEqual(child.flight, FlightSpec(.25, 3, 50, False))
        self.assertFalse(child.events[0].locked)
        # Extra parameters of 10004 are not additional releases or probes.
        refresh = ("34", "1", "10004", "3", "10311", "50", "1", "3", "sys_bd")
        self.rows[227][34] = refresh
        updated = self.catalog.fields(196, 1, .25).events[0].child
        self.assertEqual(updated, child)
        for invalid in (refresh + ("1",), (*refresh[:3], "0", *refresh[4:])):
            self.rows[227][34] = invalid
            with self.assertRaisesRegex(ValueError, "flight refresh"):
                self.catalog.fields(196, 1, .25)
        self.rows[227][34] = refresh
        self.rows[227][35] = ("35", "2", "20006")
        for keys in ("33", "34", "33*34*35", "33*33*34", "33*34*34"):
            unit[2] = keys
            with self.assertRaises(ValueError):
                self.catalog.fields(196, 1, .25)

    def test_composite_and_moving_units_cannot_be_static_fields(self):
        self.make_field()
        unit = self.rows[226][21]
        unit[3] = "2"
        with self.assertRaises(ValueError):
            self.catalog.fields(196, 1, .25)
        unit[3] = "0"
        unit[2] = "33*34"
        self.rows[227][34] = ("34", "2", "20024", "0", "2", "1", "0", "0", "")
        with self.assertRaises(ValueError):
            self.catalog.fields(196, 1, .25)

    def test_extra_unit_trigger_is_not_dropped(self):
        self.rows[226][21][2] = "33*44"
        self.rows[227][44] = ("44", "0", "10001")
        with self.assertRaises(ValueError):
            self.catalog.projectile(196, 1, .25)

    def test_other_server_trigger_is_not_dropped(self):
        self.rows[198][9] = ("9", "0", "20024")
        with self.assertRaises(ValueError):
            self.catalog.projectile(196, 1, .25)

    def test_moving_or_repeating_unit_is_not_a_locked_hit(self):
        self.rows[226][21][19] = "2"
        with self.assertRaises(ValueError):
            self.catalog.projectile(196, 1, .25)


class StateImmunityTests(unittest.TestCase):
    def test_trait_15_own_group_explicit_exclusion_and_binding(self):
        from combat_effects import resists_effect
        base = [""] * 32
        base[17] = "-1"
        child = ["", "10", "-1", "60", ""]
        rows = {(203, 60): base, (204, 10): child, (208, 8): ["8", "", "4*6"]}
        rows.update({(205, i): ["", str(i), "", "10", "19"] for i in (3, 4, 5, 6)})
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(row=lambda k: SimpleNamespace(cells=rows[t, k])))
        combat = SimpleNamespace(manager=manager)
        for override, blocked in (("", {3}), ("0", {3}), ("5", {5}), ("100008", {3, 5})):
            child[4] = override
            for now in (9, 10):
                self.assertEqual({g for g in range(3, 7) if resists_effect(combat, {3: (1, 10)}, g, now)},
                                 blocked if now < 10 else set())


class NpcCompanionTests(unittest.TestCase):
    def test_following_does_not_depend_on_faction_title_or_portrait(self):
        from field_combat import NpcSummon, Sentry
        from unittest.mock import patch
        profile = [""] * 18
        profile[0], profile[4], profile[5], profile[7], profile[12], profile[13] = "兽", "1", "2", "60", "1", "0"
        npc = [""] * 25
        npc[4], npc[24] = "4", "77"
        rows = {(306, 55): profile, (82, 9): npc, (88, 4): [""] * 24 + ["100"], (27, 169): ["", "%s的%s"]}
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(row=lambda k: SimpleNamespace(cells=rows[t, k])))
        with patch.object(Sentry, "read") as read:
            for title, portrait in (("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")):
                profile[11], profile[15] = title, portrait
                spec = NpcSummon.read(SimpleNamespace(manager=manager), ("", "0", "", "", "55", "9", "", "", ""),
                                      .25, at_source=True)
                self.assertTrue(read.call_args.kwargs["companion"])
                self.assertEqual(spec.follow_steps, 2)
                self.assertEqual(spec.title_format, "%s的兽" if title == "1" else "")
    def test_title_has_one_fixed_buffer_and_never_splits_a_character(self):
        from gateway_world_entry import encode_npc_title
        for title, expected in (("机关兽", "机关兽"), ("甲" * 32, "甲" * 31),
                                ("甲" * 31 + "a后", "甲" * 31 + "a"), ("乙\0丙", "乙")):
            packet = encode_npc_title(0x1234, title)
            self.assertEqual(packet[:4], bytes((0x71, 0x9D, 0x34, 0x12)))
            self.assertEqual(len(packet), 68)
            self.assertEqual(packet[4:], expected.encode("gb18030").ljust(64, b"\0"))

    def test_ground_selector_rejects_missing_or_nonlocal_variants_before_spawn(self):
        from field_combat import _ground_summon_variants
        from skill_catalog import SkillCatalog, SkillDefinition, SkillMethod
        catalog = SkillCatalog(None)
        row = ("",) * 6 + ("2",) + ("",) * 8
        empty = SkillMethod(20, row, ())
        for target, cross in (("20", "0"), ("30", "1")):
            event = ("101", "0", "10006", "1", "6", "40", cross, target)
            first = SkillMethod(10, row, (event,))
            skill = SkillDefinition(214, 8000, (), (first, empty, SkillMethod(30, row, ())))
            with self.assertRaisesRegex(ValueError, "incomplete summon selector|unsupported method jump"):
                _ground_summon_variants(catalog, skill, .25)


class NpcPhysicalPowerTests(unittest.TestCase):
    def test_rating_is_converted_before_flat_and_percentage_damage(self):
        from combat_effects import CombatEffect
        from field_combat import Sentry

        # Rating 1 + 3 + 10 contributes 2 of the 10 base damage.
        npc = Sentry(1, 10, 11, .1, (), (1, 1), (), (0, 0, 0), strength=3, attack_bonus=10)
        combat = SimpleNamespace(effects_by_group={
            1: CombatEffect(1, 1, 9, {(1, 16): 20000}),
            2: CombatEffect(2, 2, 9, {(0, 14): 4, (1, 14): 5000}),
        })
        self.assertEqual(npc.physical_power(combat, (), 0), 10)
        self.assertEqual(npc.physical_power(combat, (1,), 0), 16)
        self.assertEqual(npc.physical_power(combat, (1, 2), 0), 30)
        self.assertEqual(npc.physical_power(combat, (1, 2), 1), 31)


class NpcSpellPowerTests(unittest.TestCase):
    def test_derive_power_even_when_exported_total_is_stale_or_missing(self):
        from field_combat import npc_spell_power
        row = [""] * 29
        for spirit, base, total, expected in ((500, 1369, "1418", 1419), (1000, 22000, "18090", 22100),
                                              (100, 100, "", 110), (94, 640, "649", 649),
                                              (0, 0, "0", 0), (-19, 10, "", 9)):
            row[6], row[13], row[28] = str(spirit), str(base), total
            self.assertEqual(npc_spell_power(row), expected)


class CounterComboTests(unittest.TestCase):
    def test_method_mana_is_checked_before_cooldown_and_per_stage(self):
        from field_combat import FightRule, RuleOption, Sentry
        from skill_catalog import AreaAction, AreaEvent, SkillMethod, SkillSequence
        from skill_runtime import SkillTiming

        def contact(cost):
            row = ["0"] * 61
            row[6], row[39] = "10", str(cost)
            hit = ("1", "0", "10001", "5", "1", "4", "0", "180")
            return AreaAction(9, 0, SkillMethod(1, tuple(row), (hit,)), SkillTiming(.4, (.2,)),
                              (AreaEvent(hit, 1, 180),), 1, 1, 0, 1)

        # Both modifiers apply to the percentage cost, but a cost of
        # one remains one. Group preflight must sum the two results.
        percent, fixed = contact(-25), contact(1)
        sequence = SkillSequence(9, 1, 20, 0, ((0, percent), (10, fixed)))
        npc = SimpleNamespace(skill_cooldowns={1: 150}, effects={1: (1, 101)}, max_mana=403, mana=99)
        combat = SimpleNamespace(effects_by_group={
            1: SimpleNamespace(modifiers={(0, 31): 10, (1, 31): 5000, (1, 65): -5000})})
        alternate = SimpleNamespace(skill=4)
        fallback = FightRule(10, 15, 0, 0, (RuleOption(100, 4, direct=alternate),))
        boss = Sentry(1, 10, 11, .1, (), (25, 40), (), (0, 0, 0),
                      cooldowns={9: (1, 10)}, fallback=fallback)
        self.assertEqual(boss.mana_cost(npc, sequence, 100, combat), 83)
        self.assertEqual(boss.mana_cost(npc, sequence, 101, combat), 101)
        draw = Mock(return_value=0)
        self.assertIsNone(boss.attempt(npc, sequence, 101, draw, combat=combat))
        draw.assert_not_called()
        npc.mana = 101
        self.assertIs(boss.attempt(npc, sequence, 101, draw, combat=combat), alternate)
        self.assertEqual(npc.mana, 101)
        self.assertEqual(boss.mana_cost(npc, contact(0), 100, combat), 0)
        self.assertEqual(boss.mana_cost(npc, contact(2), 100, combat), 9)

    def test_cooldown_triggers_one_alternate_without_dropping_remaining_actions(self):
        from collections import deque
        from field_combat import CounterAttack, FightRule, RuleOption, Sentry
        first, second, alternate = (SimpleNamespace(skill=i) for i in range(1, 4))
        fallback = FightRule(10, 15, 0, 0, (RuleOption(100, 3, direct=alternate),))
        boss = Sentry(1, 10, 11, .1, (CounterAttack(100, first),), (25, 40), (), (0, 0, 0),
                      cooldowns={1: (1, 10), 3: (2, 10)}, fallback=fallback)
        npc = SimpleNamespace(skill_cooldowns={1: 110, 2: 105})
        queue = deque([first, second])
        draw = Mock(return_value=0)
        self.assertIsNone(boss.next_attack(npc, queue, None, 100, draw, None))
        draw.assert_called_once_with(100)
        self.assertEqual(list(queue), [second])
        self.assertIs(boss.next_attack(npc, queue, None, 101, draw, None), second)
        self.assertIs(boss.next_attack(npc, queue, None, 105, draw, None), alternate)
        self.assertIs(boss.next_attack(npc, queue, None, 110, draw, None), first)

    def test_direct_cooldown_fallback_does_not_consume_pending_combo(self):
        from collections import deque
        from field_combat import FightRule, RuleOption, Sentry
        direct, alternate, pending = (SimpleNamespace(skill=i) for i in range(1, 4))
        rule = FightRule(6, 11, 0, 0, (RuleOption(100, 1, direct=direct),))
        fallback = FightRule(10, 15, 0, 0, (RuleOption(100, 2, direct=alternate),))
        boss = Sentry(1, 10, 11, .1, (), (25, 40), (), (0, 0, 0),
                      rules=(rule,), cooldowns={1: (1, 10)}, fallback=fallback)
        queue = deque([pending])
        npc = SimpleNamespace(skill_cooldowns={1: 110})
        self.assertIs(boss.next_attack(npc, queue, None, 100, lambda n: 0, None), alternate)
        self.assertEqual(list(queue), [pending])

    def test_health_rules_use_different_endpoints_for_caster_and_target(self):
        from field_combat import FightRule
        own = FightRule(6, 10, 60, 90, ())
        other = FightRule(5, 9, 60, 90, ())
        for hp, self_match, target_match in ((0, False, False), (6000, False, False),
                                             (6001, True, False), (6100, True, True),
                                             (8999, True, True), (9000, True, False), (9001, False, False)):
            npc = SimpleNamespace(health=hp, max_health=10000)
            self.assertEqual(own.matches(npc, None, 100), self_match)
            self.assertEqual(other.matches(npc, lambda: (hp, 10000, {}), 100), target_match)

    def test_condition_groups_expire_and_distinguish_source_from_target(self):
        from field_combat import FightRule
        npc = SimpleNamespace(effects={123: (5, 105)}, cycles={})
        def target():
            return 100, 100, {124: (6, 110)}
        for kind, group, at, expected in ((7, 124, 109, True), (7, 123, 101, False),
                                          (16, 124, 110, True), (17, 123, 105, True),
                                          (8, 123, 104, True), (8, 124, 101, False)):
            self.assertEqual(FightRule(1, kind, group, 0, ()).matches(npc, target, at), expected)

    def test_condition_uncompiled_weight_keeps_its_interval(self):
        from field_combat import FightRule, RuleOption
        missing = RuleOption(60, -1, error="unknown event")
        valid = RuleOption(30, 2)
        rule = FightRule(6, 10, 0, 100, (missing, valid))
        # GetRand100 uses a 0..99 sample and cumulative >=, including equality.
        self.assertIs(rule.roll(lambda n: 60), missing)
        self.assertIs(rule.roll(lambda n: 61), valid)
        self.assertIs(rule.roll(lambda n: 90), valid)
        self.assertIsNone(rule.roll(lambda n: 91))

    def test_third_band_uses_midpoint_when_middle_distance_is_missing(self):
        from field_combat import Sentry, attack_bands
        from unittest.mock import patch

        row = ("1", "4", "3", "100*1", "", "2", "50*2", "12", "1", "20*3")
        table = SimpleNamespace(row=lambda k: SimpleNamespace(cells=row),
                                by_key={1, 2, 3})
        empty = SimpleNamespace(by_key={})
        definitions = SimpleNamespace(manager=SimpleNamespace(table=lambda t: table if t in (196, 501) else empty))
        with patch("field_combat.melee_action", side_effect=lambda _, t, skill, step: skill):
            first, middle, last = attack_bands(definitions, 1, .25)
        self.assertEqual((middle.beyond, last.beyond), (1, 2))
        enemy = Sentry(1, 10, 11, .1, first.choices, (25, 40), (), (0, 0, 0), ranged_bands=(middle, last))
        for distance, rolls, expected in ((1, [99], 1), (2, [0], 2), (2.01, [20], 3),
                                           (3, [21, 49], 2), (4, [21, 50, 99], 1)):
            draw = Mock(side_effect=rolls)
            self.assertEqual(enemy.draw_combo(draw, lambda reach: distance <= reach), (expected,))
            self.assertEqual(draw.call_count, len(rolls))

    def test_signed_group_checks_current_roll_then_restarts(self):
        from skill_runtime import select_combo_slots
        weights = (50, 50, -75, 80, 20)
        stop = Mock(side_effect=(75,))
        self.assertEqual(select_combo_slots(5, weights, stop), (1,))
        proceed = Mock(side_effect=(74, 80))
        self.assertEqual(select_combo_slots(5, weights, proceed), (1, 2, 4))
        self.assertEqual(select_combo_slots(5, (20, -60, 10), Mock(side_effect=(59, 10))), (1,))

    def test_independent_draws_do_not_renormalize_or_reuse_samples(self):
        from skill_runtime import select_combo_slots
        self.assertEqual(select_combo_slots(2, (70, 40, 100), Mock(side_effect=(69, 39, 99))), (0, 1, 2))
        self.assertEqual(select_combo_slots(4, (70, -40, 100), Mock(side_effect=(69, 40))), (0,))
        self.assertEqual(select_combo_slots(4, (70, -40, 100), Mock(side_effect=(70, 39, 99))), (1, 2))
        with self.assertRaises(ValueError):
            select_combo_slots(6, (100,), lambda n: 0)

    def test_boundary_rolls_and_partial_groups(self):
        from field_combat import CounterAttack, Sentry
        choices = tuple(CounterAttack(weight, SimpleNamespace(skill=i))
                        for i, weight in enumerate((35, 65, 40, 30, 90)))
        enemy = Sentry(1, 10, 11, .1, choices, (25, 40), (), (0, 0, 0))
        for rolls, expected in (((34, 39, 89), [0, 2, 4]), ((35, 40, 90), [1, 3]),
                                ((99, 70, 0), [1, 4]), ((0, 99, 99), [0])):
            draw = Mock(side_effect=rolls)
            self.assertEqual([a.skill for a in enemy.draw_combo(draw)], expected)
            self.assertEqual([c.args for c in draw.call_args_list], [(100,)] * 3)

    def test_partial_first_roll_can_produce_no_attack(self):
        from field_combat import CounterAttack, Sentry
        pool = (CounterAttack(15, SimpleNamespace(skill=1)),)
        enemy = Sentry(1, 10, 11, .1, pool, (25, 40), (), (0, 0, 0))
        self.assertEqual(enemy.draw_combo(lambda _: 15), ())
        self.assertIsNone(enemy.choose(99))
        self.assertEqual(enemy.choose(14).skill, 1)
        for roll in (-1, 100):
            with self.assertRaises(ValueError):
                enemy.choose(roll)


class MethodStateTests(unittest.TestCase):
    def test_selected_hidden_state_expires_without_entering_an_alternative(self):
        from combat_effects import MethodState, defensive_states
        from skill_catalog import SkillMethod

        table = SimpleNamespace(row=lambda k: SimpleNamespace(cells=("", "", "", "", "-1" if k == 99 else "19")))
        combat = SimpleNamespace(manager=SimpleNamespace(table=lambda t: {205: table}[t]))
        method = SkillMethod(12, ("",) * 6 + ("40",), (
            ("1", "0", "20024", "2", "0", "99", "1"),
            ("2", "4", "20006", "0", "0", "0", "99"),
            ("3", "0", "20024", "1", "0", "98", "0"),
            ("4", "4", "20006", "0", "0", "0", "98"),
            ("5", "0", "20024", "1", "0", "17", "0"),
        ))
        rules = tuple(MethodState.hidden(combat, method, .04))
        self.assertEqual(rules, (MethodState(99, .08, 1.08),))
        combat.method_states = {1: {1: rules, 2: rules}}
        combat.motion_methods = {1: ((0, 0), (40, 0), (40, 0))}
        cast = SimpleNamespace(skill_id=1, method_since=30, started=True, packet=bytes(9))
        player = SimpleNamespace(pending_trial_cast=cast, timed_buffs={42: (1, 50)})
        for at in (30.07, 31.08, 31.70):
            self.assertIs(defensive_states(combat, player, at), player.timed_buffs)
        self.assertEqual(set(defensive_states(combat, player, 30.08)), {42, 99})
        cast.packet = bytes(8) + bytes([0x82])
        cast.method_since = 32
        self.assertEqual(set(defensive_states(combat, player, 32.08)), {42, 99})
        player.pending_trial_cast = None
        self.assertEqual(defensive_states(combat, player, 32.09), {42: (1, 50)})


class DispelCursorTests(unittest.TestCase):
    def test_natural_jump_late_poll_handoff_and_interrupt_order(self):
        from combat_effects import DispelCursor, MethodDispels
        from skill_catalog import SkillMethod

        def clear(phase, group):
            return ("0", str(phase), "20006", "0", "0", "0", str(group), "0")

        methods = (
            SkillMethod(10, ("",) * 6 + ("2",), (
                clear(0, 1), clear(4, 2), clear(5, 3), ("0", "4", "10006", "0", "0", "0", "0", "30"))),
            SkillMethod(20, ("",) * 6 + ("1",), (clear(0, 4),)),
            SkillMethod(30, ("",) * 6 + ("3",), (clear(0, 5), clear(4, 6), clear(5, 7))),
        )
        combat = SimpleNamespace(_value=lambda raw, col: int(raw))
        route = MethodDispels.compile(combat, SimpleNamespace(methods=methods))
        for time, mode, removed in ((1, "interrupt", [1, 3, 2]), (2, "handoff", [1, 2]),
                                    (4, "interrupt", [1, 2, 5, 7, 6]), (8, "natural", [1, 2, 5, 6])):
            with self.subTest(at=time, mode=mode):
                cursor = DispelCursor(route, .04)
                calls = []
                with unittest.mock.patch("combat_effects.cleanse_effects",
                                         side_effect=lambda *a, groups, **kw: calls.extend(groups)):
                    cursor.enter(combat, {}, 0, 10)
                    cursor.advance(combat, {}, 10 + time * .04,
                                   interrupted=mode == "interrupt", handoff=mode == "handoff")
                    cursor.advance(combat, {}, 100, interrupted=True)
                self.assertEqual(calls, removed)


class DispelTests(unittest.TestCase):
    def test_dispel_modes_and_zero_quantity(self):
        from combat_effects import StateDispel

        binding = SimpleNamespace(row=lambda k: {39: SimpleNamespace(cells=("", "", "8*2*4"))}[k])
        categories = {1: 10, 2: 11, 3: 15, 4: 16, 5: 17, 6: 18, 7: 19}
        states = SimpleNamespace(row=lambda k: SimpleNamespace(cells=("", "", "", "", str(categories[k]))))
        combat = SimpleNamespace(manager=SimpleNamespace(table=lambda t: {208: binding, 205: states}[t]),
                                 _value=lambda raw, column: int(raw))

        def rule(mode, value, count=0):
            return StateDispel.on_hit(combat, ("1", "2", "20006", "0", "2", mode, value, str(count)))

        active = dict.fromkeys(reversed(categories))
        self.assertEqual(rule("2", "0").apply(combat, active), 4)
        self.assertEqual(set(active), {1, 6, 7})
        self.assertEqual(rule("3", "19").apply(combat, active), 1)
        self.assertEqual(set(active), {1, 6})
        active = dict.fromkeys(range(105, 0, -1))
        self.assertEqual(rule("1", "39", 1).apply(combat, active), 1)
        self.assertNotIn(2, active)
        self.assertEqual(rule("0", "8").apply(combat, active), 1)
        self.assertNotIn(8, active)
        categories.update(dict.fromkeys(active, 1))
        self.assertEqual(rule("2", "1").apply(combat, active), 100)
        self.assertEqual(set(active), {103, 104, 105})
        with self.assertRaises(ValueError):
            rule("4", "0")

    def test_dispel_interval_and_order_are_independent_of_acquisition(self):
        from combat_effects import cleanse_effects

        categories = {10: 1, 20: 7, 30: 0, 40: 9, 50: 11, 60: 6, 70: 8}
        table = SimpleNamespace(row=lambda key: SimpleNamespace(cells=("", "", "", "", str(categories[key]))))
        combat = SimpleNamespace(manager=SimpleNamespace(table=lambda t: {205: table}[t]))
        states = {key: (i, 200) for i, key in enumerate(reversed(categories), 1)}
        self.assertEqual(cleanse_effects(combat, states, limit=1), 1)
        self.assertEqual(set(states), {20, 30, 40, 50, 60, 70})
        self.assertEqual(cleanse_effects(combat, states, limit=0), 2)
        self.assertEqual(set(states), {30, 40, 50, 70})
        self.assertEqual(cleanse_effects(combat, states, categories=(9,)), 1)
        self.assertEqual(set(states), {30, 50, 70})


class IntervalFieldTests(unittest.TestCase):
    def test_switches_are_per_trigger_and_apply_before_same_frame_launch(self):
        from skill_catalog import _enabled_frames, _interval_switches

        def gate(frame, trigger, disabled):
            return ("9", "0", "10005", str(frame), str(trigger), str(int(disabled)), "0", "0")

        a = ("1", "1", "10002", "2")
        b = ("2", "1", "10002", "3")
        events = (a, b, gate(0, 1, True), gate(2, 1, False), gate(2, 1, True),
                  gate(3, 1, False), gate(6, 2, True), gate(0, 99, True))
        switches = _interval_switches(events, 6, "10002")
        self.assertEqual(list(_enabled_frames(a, 6, switches)), [4, 6])
        self.assertEqual(list(_enabled_frames(b, 6, switches)), [0, 3])
        self.assertNotIn("99", switches)
        with self.assertRaises(ValueError):
            _interval_switches((("1", "0", "10002", "3"), gate(0, 1, True)), 6, "10002")
        with self.assertRaises(ValueError):
            _interval_switches((a, gate(7, 1, True)), 6, "10002")

    def test_bound_units_expire_relative_to_each_launch_not_the_interval(self):
        from skill_catalog import SkillCatalog, SkillMethod
        probe = ("5", "1", "10001", "2", "1", "4", "0", "180")
        manager = SimpleNamespace(table=lambda t: SimpleNamespace(row=lambda k: SimpleNamespace(cells=probe)))
        catalog = SkillCatalog(manager)
        row, unit = ["0"] * 61, ["0"] * 32
        row[6], row[11], row[12] = "10", "1", "5"
        unit[1], unit[2], unit[4], unit[12] = "44", "5", "8", "1"
        launch = ("1", "1", "10002", "5", "44", "0", "1", "2")
        definition = SimpleNamespace(key=22, methods=(SkillMethod(1, tuple(row), (launch,)),))
        for frame, expected in ((0, [0, 2, 4, 6, 8]), (5, [0, 2, 4]), (10, [0])):
            action = catalog._field(definition, 0, launch, tuple(unit), 4, .25, launch_frame=frame)
            self.assertEqual([round(t / .04) for t in action.timing.releases], expected)


class SceneContactTests(unittest.TestCase):
    def test_rejected_players_leave_hit_budget_and_retry_keeps_original_order(self):
        from skill_catalog import SkillCatalog, SkillDefinition, SkillMethod
        row = ["0"] * 61
        row[6], row[11], row[12], row[32] = "6", "2", "1", "100"
        trigger = ("1", "0", "10001", "1", "5", "0", "0", "0")
        method = SkillMethod(1, tuple(row), (trigger,), target_mode=1)
        definition = SkillDefinition(217, 1, ("0",) * 24, (method,))
        action = SkillCatalog(None)._area(definition, 0, .25, allow_locked=True, npc_control=True)
        cast = action.start(100)
        candidates = {i: SimpleNamespace(auto_id=i, generation=i, health=10) for i in (8, 3, 2, 1, 4)}
        visits = []

        def accept(index, due, event, lock):
            visits.append(lock[0])
            if lock[0] == 1:
                return None
            return lock[0] != 3

        self.assertFalse(cast.advance(101, (), 0, candidates, accept))
        candidates[3].generation = 90
        candidates[5] = SimpleNamespace(auto_id=5, generation=5, health=10)
        self.assertTrue(cast.advance(102, (), 0, candidates, accept))
        self.assertEqual(visits, [1, 2, 3, 4])
        self.assertEqual(cast.counts, {(2, 2): 1, (4, 4): 1})

    def test_committed_contact_pauses_and_resume_rechecks_shared_hit_limits(self):
        from skill_catalog import AreaAction, SkillMethod
        event = AreaEvent(("1", "1", "10001", "1", "1", "20", "0", "180"), 5, 180)
        method = SkillMethod(1, ("0",) * 61, (), target_mode=1)
        action = AreaAction(1, 0, method, SkillTiming(1, (0,)), (event,), 0, 4, 0, 1)
        cast = action.start(100, locked=(2, 2))
        origin = (0, 0, 0)
        candidates = {i: SimpleNamespace(auto_id=i, generation=i, health=10, position=origin, size=.1)
                      for i in (1, 2, 3, 4)}
        visits = []

        def accept(index, due, event, lock):
            visits.append(lock[0])
            return lock != (2, 2) or len(visits) > 2

        def advance():
            return cast.advance(100, origin, 0, candidates, accept, count_successes=True, pause_after=(2, 2))

        self.assertFalse(advance())  # blocked on the original target
        self.assertEqual(cast.counts, {(1, 1): 1})
        self.assertFalse(advance())  # original hit committed
        self.assertEqual(cast.counts, {(1, 1): 1, (2, 2): 1})
        cast.counts[3, 3] = 1  # shared with a nested exit
        self.assertTrue(advance())
        self.assertEqual(visits, [1, 2, 2, 4])

    def test_area_rejections_retry_and_existing_recipient_after_cap(self):
        from skill_catalog import SkillCatalog, SkillDefinition, SkillMethod
        row = ["0"] * 61
        row[6], row[11], row[12], row[32] = "6", "2", "2", "100"
        probe = ("1", "0", "10001", "1", "1", "20", "0", "180")
        second = ("2", "0", "10001", "4", "1", "20", "0", "180")
        method = SkillMethod(1, tuple(row), (probe, second), target_mode=4)
        definition = SkillDefinition(196, 1, ("0",) * 24, (method,))
        action = SkillCatalog(None)._area(definition, 0, .25, allow_locked=True, npc_source=True)
        origin = (0, 0, 0)
        candidates = {i: SimpleNamespace(auto_id=i, generation=i, health=10, position=origin, size=.1)
                      for i in (4, 2, 3, 1)}
        cast = action.start(100)
        visits = []

        def accept(index, due, event, lock):
            visits.append((index, lock[0]))
            if lock[0] == 1:
                return None
            return lock[0] != 3

        self.assertFalse(cast.advance(100.05, origin, 0, candidates, accept, count_successes=True))
        self.assertEqual(cast.counts, {(2, 2): 1})
        candidates[3].generation = 90
        candidates[0] = SimpleNamespace(auto_id=0, generation=0, health=10, position=origin, size=.1)
        self.assertTrue(cast.advance(101, origin, 0, candidates, accept, count_successes=True))
        self.assertEqual(visits, [(0, 1), (0, 2), (0, 3), (0, 4), (1, 2), (1, 4)])
        self.assertEqual(cast.counts, {(2, 2): 2, (4, 4): 2})

    def test_absolute_scene_hate_can_add_up_to_twenty_five_but_percentage_cannot(self):
        from native_gateway_server import NativeGatewayServer, SentryFight
        change = NativeGatewayServer._change_sentry_threat
        fight = SentryFight(targets={(i, i): 10 for i in range(24)})
        change(fight, (24, 24), 10, True, scene_players=True)
        self.assertNotIn((24, 24), fight.targets)
        change(fight, (24, 24), -20, False, scene_players=True)
        change(fight, (25, 25), 10, False, scene_players=True)
        change(fight, (24, 24), 3, False, scene_players=True)
        self.assertEqual(fight.targets[24, 24], 4)
        self.assertNotIn((25, 25), fight.targets)


class CollisionThreatTests(unittest.TestCase):
    def compile_events(self, *triggers, npc=True, catalog=None):
        from skill_catalog import SkillCatalog, SkillDefinition, SkillMethod
        row = ["0"] * 61
        row[6], row[10], row[11], row[12] = "30", "4", "3", "2"
        method = SkillMethod(1, tuple(row), triggers)
        definition = SkillDefinition(196, 1, ("0",) * 24, (method,))
        return (catalog or SkillCatalog(None))._area(definition, 0, .25, allow_locked=True, npc_threat=npc).events

    hit = ("1", "0", "10001", "10", "1", "6", "0", "180")
    threat = ("2", "2", "20008", "0", "1", "1", "-40", "0")

    def test_terrain_bypass_preserves_geometry_and_rejects_extra_payloads(self):
        flagged = (*self.hit, "", "0", "0", "1")
        event, = self.compile_events(flagged)
        self.assertTrue(event.ignores_terrain)
        self.assertEqual((event.radius, event.arc), (1.5, 180))
        self.assertFalse(self.compile_events(self.hit)[0].ignores_terrain)
        for index, value in ((4, "0"), (8, "line"), (9, "1"), (10, "1"), (11, "2")):
            row = list(flagged)
            row[index] = value
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.compile_events(tuple(row))
        with self.assertRaises(ValueError):
            self.compile_events(flagged, npc=False)
        with self.assertRaises(ValueError):
            self.compile_events(flagged, self.hit)

    def test_ground_experiment_preserves_firewall_payload_and_terrain(self):
        from probe_ground_pools import Ground2DExperiment
        catalog = Ground2DExperiment(None, source_flying=False, target_flying=False)
        # Scale frame 72 into the 30-frame fixture; keep the scope columns intact.
        row = ('1001074', '0', '10001', '10', '1', '12', '0', '90', 'sys_bd')
        with self.assertRaises(ValueError):
            self.compile_events(row)
        for source, target in ((True, False), (False, True), (True, True), (None, False), (False, None)):
            other = Ground2DExperiment(None, source_flying=source, target_flying=target)
            with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                self.compile_events(row, catalog=other)
        for flag in ('0', '1'):
            full = (*row, '0', '0', flag)
            event, = self.compile_events(full, catalog=catalog)
            self.assertEqual(event.trigger, full)
            self.assertEqual((event.radius, event.arc, event.ignores_terrain), (3, 90, flag == '1'))
        with self.assertRaises(ValueError):
            self.compile_events(row, npc=False, catalog=catalog)
        for i in (4, 9, 10, 11, 12):
            bad = [*row, '0', '0', '0', '0']
            bad[i] = '2'
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.compile_events(tuple(bad), catalog=catalog)

    def test_firewall_3d_uses_local_height_and_projected_angle(self):
        from skill_catalog import scope_vertical_limit
        from skill_runtime import in_scope_3d
        height = scope_vertical_limit((*self.hit, 'sys_bd'), .25)

        def hit(point, **options):
            params = dict(yaw=0, pitch=0, radius=3, half_height=height,
                          half_angle=90)
            return in_scope_3d((0, 0, 0), point, **(params | options))

        self.assertTrue(hit((0, .375, -2)))
        self.assertFalse(hit((0, -.376, -2)))
        self.assertFalse(hit((0, 0, 2)))
        self.assertTrue(hit((2, 0, 0), yaw=270, half_angle=1))
        self.assertTrue(hit((0, 1, -1), pitch=45, half_angle=1))
        self.assertFalse(hit((0, 0, -1), pitch=45))
        self.assertTrue(hit((-1, 1, -1), pitch=45, yaw=35, half_angle=1))
        self.assertTrue(hit((1, 0, .01)))  # 90.57 degrees truncates to 90.
        self.assertFalse(hit((1, 0, .02)))
        self.assertTrue(hit((0, 0, -3)))
        self.assertFalse(hit((0, .3, -3)))
        self.assertTrue(hit((0, 0, -3.75), caster_size=.5, target_size=.25))
        self.assertFalse(hit((0, 0, .1), caster_size=.5))
        self.assertTrue(hit((0, 0, 0), centres_coincide=True, half_angle=1))
        self.assertFalse(hit((0, 0, 0), centres_coincide=True, inner_radius=.1))
        self.assertTrue(hit((0, 0, -1), inner_radius=1))
        self.assertTrue(hit((1, 0, -4), segment_end=(0, 0, -5), radius=1))
        self.assertFalse(hit((0, 0, -6.1), segment_end=(0, 0, -5), radius=1))
        self.assertFalse(hit((0, 0, -4), segment_end=(0, 0, 0)))

    def test_type_one_scope_vertical_limit(self):
        from skill_catalog import scope_vertical_limit
        self.assertEqual(scope_vertical_limit(self.hit, .25), .375)
        for text, expected in (('', .375), ('sys_bd', .375), ('0', .375), ('1', .125),
                               ('13', 1.625), ('1000', 125), (' +04*9', .5), ('-2', -.25)):
            with self.subTest(text=text):
                self.assertEqual(scope_vertical_limit((*self.hit, text), .25), expected)
        with self.assertRaises(ValueError):
            scope_vertical_limit((*self.hit, '2147483648'), .25)
        with self.assertRaises(ValueError):
            scope_vertical_limit((*self.hit[:4], '10', *self.hit[5:], '2*6'), .25)

    def test_mixed_scope_retry_preserves_order_and_rejects_replacements(self):
        from probe_ground_pools import Ground2DExperiment
        from skill_catalog import AreaCast, ScopePose
        catalog = Ground2DExperiment(None, source_flying=False, target_flying=False)
        event, = self.compile_events((*self.hit, 'sys_bd'), catalog=catalog)
        for limit in (1, 2):
            action = SimpleNamespace(events=(event,), limit=limit, repeats=1)
            times = SimpleNamespace(due=lambda now, cursor: enumerate((1,)[cursor:], cursor))
            cast = AreaCast(action, times, None)
            actors = {k: SimpleNamespace(auto_id=k, position=(0, 0, -1), health=10,
                                          generation=1, size=0) for k in (5, 3, 4, 2, 1)}
            scans, attempts = [], []

            def pose(event, due, obj):
                scans.append(obj.auto_id)
                return ScopePose(False, obj.auto_id % 2 == 1, .25, 0, None, False)

            def accept(index, due, probe, lock):
                attempts.append((due, lock))
                return {1: None, 2: False}.get(lock[0], True)

            def advance(now):
                return cast.advance(now, (0, 0, 0), 0, actors, accept, count_successes=True, scope_at=pose)

            self.assertFalse(advance(1))
            self.assertFalse(cast.counts)
            actors[2].generation += 1
            actors[3].health = 0
            self.assertTrue(advance(5))
            self.assertTrue(advance(6))
            self.assertEqual(attempts, [(1, (k, 1)) for k in [1, 2, 4, 5][:2 + limit]])
            self.assertEqual(cast.counts, {(k, 1): 1 for k in (4, 5)[:limit]})
            self.assertCountEqual(scans, actors.keys())

    def test_mixed_scope_merges_before_quota_and_rechecks_flight(self):
        from probe_ground_pools import Ground2DExperiment
        from skill_catalog import AreaCast, ScopePose
        catalog = Ground2DExperiment(None, source_flying=False, target_flying=False)
        event, = self.compile_events((*self.hit, 'sys_bd'), catalog=catalog)
        action = SimpleNamespace(events=(event, event), limit=2, repeats=2)
        times = SimpleNamespace(due=lambda now, cursor: enumerate((1, 2)[cursor:], cursor))
        cast = AreaCast(action, times, None)
        # First by ID is too high. Next two must share the two available slots.
        actors = {k: SimpleNamespace(auto_id=order, position=(0, y, -1), health=10,
                                     generation=1, size=0, flying=flight)
                  for k, order, y, flight in ((4, 40, 0, False), (3, 30, 1, False),
                                              (2, 20, .25, True), (1, 10, 1, True))}
        ground, hits = [], []

        def pose(event, due, obj):
            return ScopePose(due == 2, obj.flying, .25, 0, None, False)

        def terrain(obj, radius):
            ground.append(obj.auto_id)
            return True

        def accept(index, due, probe, lock):
            hits.append((due, lock[0]))
            return True

        self.assertTrue(cast.advance(2, (0, 0, 0), 0, actors, accept, in_range=terrain, scope_at=pose))
        self.assertEqual(ground, [40, 30])
        self.assertEqual(hits, [(1, 2), (1, 3), (2, 2)])
        with self.assertRaises(ValueError):
            ScopePose(None, False, .25, 0, None, False)

    def test_ground_scope_samples_each_probe_before_limit_and_freezes_retry(self):
        from probe_ground_pools import Ground2DExperiment, ground_scope_filter
        from skill_catalog import AreaCast
        catalog = Ground2DExperiment(None, source_flying=False, target_flying=False)
        event, = self.compile_events((*self.hit, 'sys_bd'), catalog=catalog)
        action = SimpleNamespace(events=(event,) * 3, limit=1, repeats=3)
        times = SimpleNamespace(due=lambda now, cursor: enumerate((1, 2, 3)[cursor:], cursor))
        cast = AreaCast(action, times, None)
        actors = {i: SimpleNamespace(position=(1, 0, 0), health=10, size=0, generation=1,
                                    flight={1: state, 2: False, 3: False})
                  for i, state in enumerate((True, None, False), 1)}
        source = SimpleNamespace(flight={1: False, 2: True, 3: False})
        scope = ground_scope_filter(source, lambda obj, due: obj.flight[due])
        calls = []

        def accept(index, due, probe, lock):
            calls.append((due, lock))
            return len(calls) > 1

        args = (3, (0, 0, 0), 270, actors, accept)
        self.assertFalse(cast.advance(*args, scope_filter=scope))
        actors[3].flight[1] = True
        self.assertTrue(cast.advance(*args, scope_filter=scope))
        self.assertEqual(calls, [(1, (3, 1)), (1, (3, 1)), (3, (3, 1))])
        self.assertEqual(cast.counts, {(3, 1): 2})

    def test_ground_firewall_turns_with_caster_and_includes_edges(self):
        from probe_ground_pools import Ground2DExperiment
        from skill_catalog import AreaCast
        catalog = Ground2DExperiment(None, source_flying=False, target_flying=False)
        row = ('1001074', '0', '10001', '10', '1', '12', '0', '90', 'sys_bd')
        event, = self.compile_events(row, catalog=catalog)
        cast = AreaCast(SimpleNamespace(limit=10, repeats=1), None, None)
        points = [(3, 0), (-3, 0), (0, 2), (0, -2), (3.01, 0), (-3.01, 0)]
        actors = {i: SimpleNamespace(position=(x, 0, z), size=0, generation=1, health=100)
                  for i, (x, z) in enumerate(points, 1)}
        for yaw, front in ((270, 1), (90, 2)):
            with self.subTest(yaw=yaw):
                hits = cast._targets(event, actors, (0, 0, 0), yaw, 0, None, True)
                self.assertEqual(hits, [(front, 1), (3, 1), (4, 1)])

    def test_contact_threat_is_bound_to_each_probe_only(self):
        later = ("3", "0", "10001", "20", "1", "6", "0", "180")
        end = ("4", "4", "20008", "0", "1", "0", "-80000", "0")
        events = self.compile_events(self.hit, self.threat, end, later)
        self.assertEqual([(e.non_contact, e.contact_threat, e.threat_percentage, e.threat_delta) for e in events],
                         [(False, -40, True, None), (False, -40, True, None), (True, 0, False, -80000)])

    def test_unsupported_target_mode_or_additional_trigger_is_rejected(self):
        for index, value in ((3, "1"), (4, "3"), (5, "2"), (7, "6386")):
            trigger = list(self.threat)
            trigger[index] = value
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.compile_events(self.hit, tuple(trigger))
        with self.assertRaises(ValueError):
            self.compile_events(self.hit, self.threat, self.threat)
        with self.assertRaises(ValueError):
            self.compile_events(self.hit, self.threat, npc=False)


class SkillLinkTests(unittest.TestCase):
    def setUp(self):
        from skill_catalog import SkillCatalog

        self.rows = {key: {} for key in (196, 197, 198, 214, 217, 220, 1362, 1365)}
        for skill in (1, 2, 3):
            group, method = ["0"] * 24, ["0"] * 61
            group[1], group[2], group[6], group[23] = str(skill), str(skill), "72", "1"
            method[1], method[2], method[6], method[32] = str(skill), str(skill), "10", "100"
            method[10:13] = "4", "1", "1"
            self.rows[196][skill], self.rows[197][skill] = group, method
            self.rows[198][skill] = (str(skill), "0", "10001", "3", "0", "6", "0", "60")
        self.link(1, 2)
        self.link(2, 3, kind="7", value="10")
        self.catalog = SkillCatalog(SimpleNamespace(table=lambda t: SimpleNamespace(
            by_key=self.rows[t], row=lambda k: SimpleNamespace(cells=tuple(self.rows[t][k])))))

    def link(self, skill, destination, *, kind="0", value="0", phase="4"):
        event = str(100 + skill)
        self.rows[197][skill][2] = f"{skill}*{event}"
        self.rows[198][int(event)] = (event, phase, "10006", "0", kind, value, "1", str(destination), "")

    def test_preserves_original_events_and_compiles_the_full_path(self):
        from field_combat import melee_action
        original = self.catalog[196, 1]
        chain = melee_action(self.catalog, 196, 1, .25)
        self.assertIsNone(chain.within)
        self.assertEqual((chain.skill, chain.successor.skill, chain.successor.successor.skill), (1, 2, 3))
        self.assertEqual(chain.successor.within, 2.5)
        self.assertIs(original, self.catalog[196, 1])
        self.assertTrue(original.methods[0].triggers(10006))
        self.assertFalse(chain.source.method.triggers(10006))

    def test_signed_recipient_hate_keeps_method_values_and_shadow_boundaries(self):
        from field_combat import melee_action
        row = self.rows[197][3]
        row[45:47] = "-20001", "100"
        chain = melee_action(self.catalog, 196, 1, .25)
        self.assertEqual(chain.successor.successor.method.row[45:47], ("-20001", "100"))
        with self.assertRaisesRegex(ValueError, "unsupported melee skill"):
            melee_action(type(self.catalog)(self.catalog.manager, shadow=True), 196, 3, .25)
        for row[45] in ("-100001", "12*3", "2147483648"):
            with self.subTest(value=row[45]), self.assertRaises(ValueError):
                melee_action(type(self.catalog)(self.catalog.manager), 196, 3, .25)

    def test_locked_self_probe_must_not_inherit_the_hate_target(self):
        from field_combat import melee_action
        self.rows[196][3][23] = "4"
        self.rows[197][3][2] = "13*3"
        self.rows[198][13] = ("13", "0", "10010", "0", "0", "0", "0", "6")
        with self.assertRaisesRegex(ValueError, "locked self probe"):
            melee_action(self.catalog, 196, 3, .25)

    def test_natural_exit_with_distance_condition(self):
        from field_combat import melee_action
        self.link(1, 2, kind="7", value="5", phase="3")
        link = melee_action(self.catalog, 196, 1, .25)
        self.assertEqual((link.within, link.successor.skill), (1.25, 2))

    def test_rejects_cycle_missing_skill_and_unhandled_condition(self):
        from field_combat import melee_action
        for destination, options in ((1, {}), (4, {}), (3, dict(kind="6")), (3, dict(phase="2"))):
            self.link(2, destination, **options)
            with self.subTest(destination=destination, options=options), self.assertRaises(ValueError):
                melee_action(type(self.catalog)(self.catalog.manager), 196, 1, .25)


class MethodJumpTests(unittest.TestCase):
    def test_shadow_exit_preserves_other_distances_and_same_group_jumps(self):
        from skill_catalog import SkillMethod
        def jump(kind, cross, target):
            return ("1", "4", "10006", "0", kind, "6", cross, target)

        skipped = (jump("7", "1", "2001"), jump("7", "1", "3001"))
        kept = (jump("7", "1", "6012"), jump("7", "0", "3001"), jump("0", "1", "2001"))
        raw = SkillMethod(33, (), skipped + kept)
        self.assertEqual(raw.shadow_exit().events, kept)
        self.assertEqual(raw.events, skipped + kept)

    def test_lucky_jump_has_own_roll_scale_threshold_and_seed(self):
        from skill_catalog import MethodJump, first_packet_seed
        from skill_runtime import method_random
        entry = MethodJump(8, 1, 1, frozenset(), 0)
        # Seed 48 gives 54/10000. A regular 1% jump would see 54/100.
        self.assertEqual(method_random(48) % 10000, 54)
        self.assertTrue(entry.matches(0, {}, {}, False, 48))
        self.assertFalse(MethodJump(6, 1, 1, frozenset(), 0).matches(0, {}, {}, False, 48))
        self.assertFalse(entry.matches(0, {}, {}, False, 48, lucky_rate=-4600))
        self.assertTrue(entry.matches(0, {}, {}, False, 48, lucky_rate=-4500))
        self.assertEqual(first_packet_seed((entry,), 3, 48), 862443242)

    def test_distance_checks_current_horizontal_gap_including_equality(self):
        from skill_runtime import method_jump_distance
        definition = SimpleNamespace(methods=(object(),))
        event = ("1", "4", "10006", "0", "7", "5", "0", "0")
        jump = MethodJump.read(None, definition, 0, event)
        for x, expected in ((1.875, True), (1.8750002, False), (.2, True)):
            gap = method_jump_distance((0, 100, 0), (x, 0, 0), .25, .375)
            self.assertEqual(jump.matches(0, {}, {}, False, 0, within=lambda y: gap <= y * .25), expected)
        self.assertEqual(gap, 0)
        with self.assertRaises(ValueError):
            jump.matches(0, {}, {}, False, 0)
        with self.assertRaises(ValueError):
            MethodJump.read(None, definition, 0, event[:5] + ("-1", "0", "0"))

    def test_source_and_recipient_bindings_at_deadline(self):
        binding = SimpleNamespace(cells=("", "", "301*302*303"))
        manager = SimpleNamespace(table=lambda t: {208: SimpleNamespace(row=lambda k: {31: binding}[k])}[t])
        definition = SimpleNamespace(slot=lambda k: {22: 2}[k])
        source = {302: (1, 101)}
        target = {303: (2, 103)}
        for kind, expected in ((1, False), (2, True), (9, True), (10, False)):
            event = ("12", "4", "10006", "0", str(kind), "100031", "0", "22")
            jump = MethodJump.read(manager, definition, 0, event)
            self.assertEqual(jump.destination, 2)
            self.assertEqual(jump.matches(101, source, target, False, 0), expected)
            self.assertEqual(jump.matches(103, source, target, False, 0), kind in (2, 10))

    def test_jump_order_stops_after_first_match_and_rechecks_on_exit(self):
        down = MethodJump(5, 0, 1, frozenset(), 0)
        stop = MethodJump(0, 0, 2, frozenset(), 0)
        step = BranchStep(SimpleNamespace(frames=52), None, (), (down, stop))
        for before in (False, True):
            cast = BranchCast(BranchAction(10, 1, (step, step)), (17, 1), 0, 100)
            self.assertIs(cast.transition({}, {}, before), step)
            self.assertAlmostEqual(cast.at, 102.08)
            self.assertIsNone(cast.transition({}, {}, not before))
            self.assertEqual(cast.cursor, 2 if before else 1)

    def test_late_roll_uses_announced_seed_and_failure_preserves_remaining_frames(self):
        from skill_catalog import SkillCatalog, SkillMethod
        from skill_runtime import method_random
        # A first-frame comparison uses the shared packet seed for all
        # thresholds. No match leaves the default method at frame 2.
        events = tuple((str(i), "0", "10006", "1", "6", str(limit), "0", str(i))
                       for i, limit in enumerate((20, 50, 70), 2))
        method = SkillMethod(10, ("",) * 6 + ("2",), events)
        frame = SkillCatalog._decision_frame(method, events)
        definition = SimpleNamespace(slot=lambda k: k)
        jumps = tuple(MethodJump.read(None, definition, 0, e, decision_frame=frame) for e in events)
        selector = BranchStep(method, None, (), jumps, frame)
        strike = BranchStep(SimpleNamespace(frames=34), None, (), ())
        plan = BranchAction(10, 1, (selector,) + (strike,) * 4)
        for sample, slot in ((19, 2), (20, 3), (49, 3), (50, 4), (69, 4), (70, 1)):
            seed = next(n for n in range(10000) if method_random(n) % 100 == sample)
            cast = BranchCast(plan, (17, 1), 0, 100, fresh_seed=seed)
            self.assertIs(cast.transition({}, {}, False), selector)
            self.assertEqual((cast.elapsed, cast.seed), (1, seed))
            cast.announced = True
            self.assertIsNone(cast.transition({}, {}, False))
            self.assertEqual((cast.cursor, cast.elapsed), (slot, 2 if slot == 1 else 1))
            self.assertIs(cast.transition({}, {}, False), strike)
            self.assertEqual(cast.elapsed, 36 if slot == 1 else 35)
        for extra in (("9", "0", "10006", "2"), ("9", "0", "10001", "1"), ("9", "4", "10006", "1")):
            mixed = SkillMethod(method.key, method.row, events + (extra,))
            with self.assertRaisesRegex(ValueError, "timed selector"):
                SkillCatalog._decision_frame(mixed, mixed.triggers(10006))

    def test_entry_roll_uses_previous_seed_and_holds_destination_until_next_tick(self):
        jump = MethodJump(6, 40, 2, frozenset(), 0)
        selector = BranchStep(SimpleNamespace(frames=3), None, (jump,), ())
        strike = BranchStep(SimpleNamespace(frames=26), None, (), ())
        plan = BranchAction(10, 1, (selector, strike, strike))
        # The prior roll is 39, the next draw would roll 40. Swapping them
        # would incorrectly take the three-frame selector.
        cast = BranchCast(plan, (17, 1), 75, 100, fresh_seed=42)
        self.assertIsNone(cast.transition({}, {}, False))
        self.assertEqual((cast.cursor, cast.elapsed, cast.seed), (2, 1, 75))
        self.assertIs(cast.transition({}, {}, False), strike)
        self.assertEqual((cast.elapsed, cast.seed), (27, 42))

        ordinary = BranchCast(plan, (17, 1), 42, 100, fresh_seed=75)
        self.assertIs(ordinary.transition({}, {}, False), selector)
        self.assertEqual((ordinary.elapsed, ordinary.seed), (3, 134977382))

    def test_zero_frame_selector_and_exit_jump_take_only_one_task_tick(self):
        jump = MethodJump(6, 40, 2, frozenset(), 0)
        selector = BranchStep(SimpleNamespace(frames=0), None, (), (jump,))
        strike = BranchStep(SimpleNamespace(frames=10), None, (), ())
        cast = BranchCast(BranchAction(10, 1, (selector, strike, strike)), (17, 1), 42, 100, fresh_seed=75)
        self.assertIs(cast.transition({}, {}, False), selector)
        cast.announced = True
        self.assertIsNone(cast.transition({}, {}, False))
        self.assertEqual((cast.cursor, cast.elapsed, cast.seed), (2, 1, 75))
        self.assertIs(cast.transition({}, {}, False), strike)
        self.assertEqual(cast.elapsed, 11)

    def test_rejects_cross_skill_and_backward_transitions(self):
        definition = SimpleNamespace(slot=lambda k: {11: 0, 22: 1}[k])
        for cross, method in (("1", "22"), ("0", "11")):
            event = ("12", "4", "10006", "0", "0", "0", cross, method)
            with self.assertRaises(ValueError):
                MethodJump.read(None, definition, 0, event)


class GroundMotionTests(unittest.TestCase):
    def test_npc_and_player_update_on_their_own_five_tick_schedule(self):
        for actor in range(40, 45):
            start = (0., 0., 0.)
            end = (10., 0., 0.)
            npc = NpcGroundMotion.start(start, end, .1, 100, actor)
            player = GroundMotion(start, end, .1, GroundMotion.update_count(100, actor))
            for tick in range(1, 11):
                now = 100 + tick * .04
                self.assertEqual(npc.advance(now, actor) is not None, tick % 5 == actor % 5)
                self.assertEqual(player.advance(now, actor) is not None, (tick + actor) % 5 == 0)
            self.assertEqual(npc.travelled, 1.)
            self.assertEqual(npc.travelled, player.travelled)


class TargetShiftTests(unittest.TestCase):
    def test_push_uses_facing_at_overlap_and_target_bearing_otherwise(self):
        shift = TargetShift("push", 2)
        origin = (0, 4, 0)
        x, y, z = shift.endpoint(origin, (.01, 5, -.01), 0, .25)
        self.assertAlmostEqual(x, .01)
        self.assertEqual(y, 5)
        self.assertAlmostEqual(z, -.51)
        self.assertEqual(shift.endpoint(origin, (.02, 5, 0), 0, .25), (.52, 5, 0))

    def test_push_uses_table_speed_and_retains_optional_landing(self):
        plain = TargetShift("push", 2).push_posture(10, .04, .25, .16)
        self.assertEqual(plain, HitPosture(3, 2, 0, 10.12))
        self.assertIsNone(plain.following(.04))
        for frames, actual in ((0, 100), (25, 25)):
            push = TargetShift("push", 10, frames).push_posture(10, .04, .25, .16)
            self.assertEqual(push, HitPosture(4, 10, actual, 10.6))
            self.assertEqual(push.following(.04), HitPosture(1, actual, 0, 10.6 + .04 * actual))
        with self.assertRaises(ValueError):
            TargetShift("source").push_posture(10, .04, .25, .16)

    def test_transfer_destination_is_independent_of_the_pull_limit(self):
        pull = TargetShift("area", 2)
        source, target = (2, 1, 8), (2, 4, 8.25)
        self.assertEqual(pull.endpoint(source, target, 0, .25), target)
        self.assertEqual(TargetShift("source").endpoint(source, target, 0, .25), (2, 4, 8))


class HitPostureTests(unittest.TestCase):
    def test_push_fall_stand_deadlines_are_relative_to_the_hit(self):
        start = HitPosture.start(4, 6, 0, 10, .04, travel_steps=16)
        self.assertEqual((start.kind, start.first, start.second), (4, 6, 100))
        down = start.following(.04)
        self.assertEqual((down.kind, down.first, down.second), (1, 100, 0))
        self.assertAlmostEqual(down.until, 14.64)
        standing = down.following(.04)
        self.assertEqual((standing.kind, standing.first, standing.second), (2, 30, 0))
        self.assertAlmostEqual(standing.until, 15.84)
        self.assertIsNone(standing.following(.04))

    def test_explicit_down_time_and_plain_push_are_distinct(self):
        down = HitPosture.start(4, 5, 25, 20, .04, travel_steps=10).following(.04)
        self.assertEqual(down, HitPosture.start(1, 25, 0, 20.4, .04))
        self.assertIsNone(HitPosture.start(3, 5, 0, 20, .04, travel_steps=10).following(.04))
        with self.assertRaises(ValueError):
            HitPosture.start(4, 2, 20, 100, .04)


class SkillTimingTests(unittest.TestCase):
    def test_frame_zero_and_exact_expiry_are_both_eligible(self):
        self.assertEqual(trigger_frames(0, 4, 4), (4,))
        self.assertEqual(trigger_frames(1, 4, 8), (0, 4, 8))
        self.assertEqual(trigger_frames(1, 4, 7), (0, 4))
        self.assertEqual(trigger_frames(1, 4, 0), (0,))
        for args in ((0, 8, 7), (1, 0, 24), (1, -1, 24), (4, 0, 24)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                trigger_frames(*args)

    def test_simultaneous_events_and_late_poll_do_not_drift_or_duplicate(self):
        timing = SkillTiming(1, (0, .2, .2, 1.5), .1)
        cast = timing.start(10)
        self.assertEqual((cast.cost_at, cast.ready_at), (10.1, 11))
        self.assertEqual(list(cast.due(10, 0)), [(0, 10)])
        self.assertEqual(list(cast.due(11, 1)), [(1, 10.2), (2, 10.2)])
        self.assertEqual(list(cast.due(12, 3)), [(3, 11.5)])
        self.assertEqual(list(cast.due(12, 4)), [])
        self.assertEqual(timing.start(10, interval=3).ready_at, 13)
        self.assertEqual(timing.start(10, interval=.5).ready_at, 11)

    def test_bad_timing_never_reorders_events(self):
        for delays in [(), (-1,), (1, .5), (float("nan"),), (float("inf"),)]:
            with self.subTest(delays=delays), self.assertRaises(ValueError):
                SkillTiming(2, delays)
        with self.assertRaises(ValueError):
            list(SkillTiming(1, (.2,)).start(0).due(2, -1))


class SkillTargetTests(unittest.TestCase):
    origin = (0, 0, 0)

    def setUp(self):
        def actor(x, z, hp=100):
            return SimpleNamespace(position=(x, 0, z), generation=3, size=.5, health=hp)
        self.actors = [(7, actor(2, 0)), (3, actor(-2, 0)), (1, actor(3, 0)),
                       (2, actor(0, 0, hp=0)), (9, actor(1, 0))]

    def test_ground_segment_caps_and_heading(self):
        probe = AreaEvent((), segment_length=5)
        for x, z, distance in ((-3, 0, 0), (-2, 1, 1), (1, 0, 1), (-8, 4, 5)):
            self.assertAlmostEqual(probe.ground_distance(self.origin, 90, (x, 100, z)), distance, places=5)
        self.assertAlmostEqual(probe.ground_distance((3, 0, 4), 180, (3, 0, 10)), 1)
        self.assertEqual(probe.ground_distance((1200, 0, 400), 90, (1197, 0, 401)), 1)
        self.assertGreater(probe.ground_distance((1200, 0, 400), 90, (1197, 0, 401.001)), 1)
        self.assertEqual(AreaEvent(()).ground_distance(self.origin, 90, (-3, 0, 4)), 5)

    def test_segment_overlap_and_half_angle(self):
        probe = AreaEvent.ground_segment(("1", "0", "10001", "1", "7", "3", "0", "20", "30"), .25)
        self.assertTrue(probe.covers_segment(self.origin, 90, (.4, 0, 0), .25, .25))
        self.assertFalse(probe.covers_segment(self.origin, 90, (.6, 0, 0), .25, .25))
        self.assertFalse(probe.covers_segment(self.origin, 90, (-1, 0, .45), .25, .25))
        self.assertTrue(probe.covers_segment(self.origin, 90, (-1, 0, .3), .25, .25))
        with self.assertRaises(ValueError):
            AreaEvent.ground_segment((*probe.trigger, "1"), .25)

    def test_segment_retries_preserve_order_and_limits(self):
        from skill_catalog import AreaAction, SkillMethod

        trigger = ("1", "0", "10001", "5", "7", "2", "0", "90", "24")
        probe = AreaEvent.ground_segment(trigger, .25)
        method = SkillMethod(1, ("0",) * 61, (trigger,))
        action = AreaAction(9, 0, method, SkillTiming(.8, (.2, .4)), (probe, probe), 2, 2, 0, 1)
        cast = action.start(0)
        targets = {i: SimpleNamespace(position=(x, 0, 0), health=100, size=.25, generation=1)
                   for i, x in ((3, -3), (2, -6), (1, -5))}
        calls = []

        def accept(index, due, event, lock):
            calls.append((index, due, lock))
            return len(calls) != 2

        self.assertFalse(cast.advance(.2, self.origin, 90, targets, accept))
        self.assertEqual(cast.counts, {(1, 1): 1})
        targets[2].generation = 2
        self.assertTrue(cast.advance(.4, self.origin, 90, targets, accept))
        self.assertEqual(calls, [(0, .2, (1, 1)), (0, .2, (2, 1)), (1, .4, (2, 2))])
        self.assertEqual(cast.counts, {(1, 1): 1, (2, 2): 1})

    def test_method_heading_truncates_after_the_half_turn_offset(self):
        for x, z, expected in ((1, 0, 270), (-1, 0, 90), (0, 1, 180), (0, -1, 0), (0, 0, 270),
                               (1, 2, 207), (1, -2, 334), (-1, 2, 154), (-1, -2, 27),
                               (-1, .0001, 90), (-1, -.0001, 90)):
            with self.subTest(x=x, z=z):
                self.assertEqual(method_heading(self.origin, (x, 0, z)), expected)

    def test_order_and_limits_are_applied_after_range_and_angle(self):
        self.assertEqual(select_targets(self.actors, self.origin, radius=2, caster_size=.5, limit=3),
                         [(9, 3), (3, 3), (7, 3)])
        self.assertEqual(select_targets(self.actors, self.origin, radius=2, caster_size=.5,
                                        limit=2, by_id=True, yaw=270, half_angle=45),
                         [(1, 3), (7, 3)])
        self.assertEqual(select_targets(self.actors, self.origin, radius=1.5, exclude=9),
                         [(3, 3), (7, 3)])

    def test_type_ten_sorts_then_shuffles_before_limiting(self):
        # Hand vectors for actor seeds 0 and 2211. A mixed seed of zero is valid.
        for actors in (self.actors, self.actors[::-1]):
            for seed, targets in ((0, [9, 7, 1]), (2211, [7, 9, 3])):
                self.assertEqual(select_targets(actors, self.origin, radius=4, limit=3,
                                                shuffle_seed=seed ^ 2211), [(i, 3) for i in targets])

    def test_locked_target_cannot_be_replaced_after_death_or_respawn(self):
        for lock in ((7, 2), (2, 3), (11, 3)):
            self.assertEqual(select_targets(self.actors, self.origin, radius=4, locked=lock), [])
        self.assertEqual(select_targets(self.actors, self.origin, radius=4, locked=(7, 3)), [(7, 3)])

    def test_ground_range_and_overlapping_targets_have_explicit_rules(self):
        self.assertEqual(select_targets(self.actors, self.origin, radius=.5,
                                        in_range=lambda obj, reach: obj.position[0] == 6 * reach), [(1, 3)])
        self.assertTrue(in_arc(self.origin, (0, 0, -1), 359, 1))
        self.assertFalse(in_arc(self.origin, (0, 0, -1), 358, 1))
        self.actors[0][1].position = self.origin
        self.assertEqual(select_targets(self.actors, self.origin, radius=0, yaw=0, half_angle=0,
                                        allow_overlap=True), [(7, 3)])
        self.assertEqual(select_targets(self.actors, self.origin, radius=0, yaw=0, half_angle=0), [])


    def test_locked_contact_uses_the_same_rear_overlap_rule(self):
        contact = ContactAction(1, 0, None, SkillTiming(1, (.1,)), 3, 2, 45, 0)
        self.assertTrue(contact.connects(self.origin, (-.5, 0, 0), 270, lambda reach: .5 <= .6 + reach))
        self.assertFalse(contact.connects(self.origin, (-1, 0, 0), 270, lambda reach: 1 <= .6 + reach))

    def test_locked_contact_rotates_the_arc_independently_of_the_source(self):
        contact = ContactAction(1, 0, None, SkillTiming(1, (.1,)), 3, 2, 45, 0, rotation=180)
        self.assertTrue(contact.connects(self.origin, (-1, 0, 0), 270, lambda radius: radius >= 1))
        self.assertFalse(contact.connects(self.origin, (1, 0, 0), 270, lambda radius: radius >= 1))

    def test_arc_accepts_only_overlapping_rear_targets(self):
        # Only actor 9 touches the caster at a combined radius of one.
        for in_range in (None, lambda obj, reach: abs(obj.position[0]) <= 1 + reach):
            self.assertEqual(select_targets(self.actors, self.origin, radius=4, caster_size=.5, yaw=90,
                                            half_angle=10, allow_overlap=True, in_range=in_range), [(9, 3), (3, 3)])


class GroundLineTests(unittest.TestCase):
    def test_seed_is_reused_and_spread_is_half_open(self):
        line = GroundLine.read(("1", "0", "10010", "0", "0", "180", "60", "12"), .25)
        self.assertEqual(line.distance, 3)
        self.assertEqual(line.heading(90, 0), 296)
        self.assertEqual({line.heading(90, seed) for seed in range(10000)}, set(range(210, 330)))
        self.assertEqual(line.heading(90, 0), 296)

    def test_scheduled_attack_point_can_preserve_the_source_heading(self):
        event = ("1", "0", "10010", "25", "0", "180", "0", "45", "1")
        line = GroundLine.read(event, .25, scheduled=True)
        self.assertTrue(line.keep_facing)
        self.assertEqual(line.heading(90, 0), 270)
        self.assertFalse(GroundLine.read(event[:-1], .25, scheduled=True).keep_facing)
        with self.assertRaises(ValueError):
            GroundLine.read(event, .25)

    def test_reject_arc_with_unresolved_anchor_or_additional_arguments(self):
        for anchor, spread, tail in ((1, 0, ""), (0, -1, ""), (3, 0, "1*1")):
            with self.assertRaises(ValueError):
                GroundLine.read(("1", "0", "10010", "2", str(anchor), "0", str(spread), "12", tail),
                                .25, scheduled=True)


class SkillRuntimeTests(unittest.TestCase):
    def test_zero_coefficient_is_not_a_missing_channel(self):
        from skill_catalog import SkillMethod
        from trial_combat import TrialCombat

        def build(*terms):
            method = SkillMethod(1, ("",) * 31 + terms, ())
            return method.percentage_damage(level=90, luck=119, physical_power=500, spell_power=120,
                                            defense=0, resistance=0, physical_factor=9, spell_factor=8)

        mixed = build("125", "0", "", "35")
        self.assertEqual(mixed.resolve(TrialCombat, None), 167)
        self.assertEqual(mixed.resolve(TrialCombat, None, channels=(False, True)), 42)
        self.assertEqual(mixed.resolve(TrialCombat, None, channels=(True, False)), 125)
        empty = build("", "", "150", "0")
        self.assertIsNone(empty.physical)
        self.assertIsNotNone(empty.spell)
        self.assertEqual(empty.resolve(TrialCombat, None), 0)
        self.assertIsNone(empty.resolve(TrialCombat, None, channels=(True, False)))
        for terms in (("", "", "", ""), ("-100030", "100", "", ""), ("100", "0")):
            with self.assertRaises(ValueError):
                build(*terms)

    def test_post_curve_defense_rate_precedes_critical(self):
        from trial_combat import TrialCombat
        hit = SkillHit(level=10, luck=100, physical=DamagePart(10000, 0, 100, 100, 0, 0),
                       spell=DamagePart(10000, 0, 100, 20, 0, 0))
        self.assertEqual(hit.resolve(TrialCombat, None), 4500 + 5000)
        # The x87 multiplication uses the stored float 0.699999988...
        # against the integer rates 5500 and 5000 before truncating.
        critical = Mock()
        critical.resolve.side_effect = lambda combat, amount, *a, **kw: 2 * amount
        self.assertEqual(hit.resolve(TrialCombat, critical, reduction_bonus=-3000), (6151 + 6501) * 2)
        self.assertEqual([call.args[1] for call in critical.resolve.call_args_list], [6151, 6501])
        self.assertEqual(hit.resolve(TrialCombat, None, channels=(False, True), reduction_bonus=-3000), 6501)

    def test_mixed_skill_resolves_both_channels_before_applying_output_bonus(self):
        combat = SimpleNamespace(physical_noncritical=Mock(return_value=11),
                                 spell_noncritical=Mock(return_value=5))
        critical = Mock(landed=True)
        critical.resolve.side_effect = lambda combat, amount, *a, **kw: amount
        hit = SkillHit(level=90, luck=114, physical=DamagePart(30, 7, 135, 40, 9, 50),
                       spell=DamagePart(20, 3, 110, 10, 8, 75, 70),
                       critical_resist=45, method=(10, 20, 30), attacking=(7,), defending=(8,),
                       output_bonus=5000)
        self.assertEqual(hit.resolve(combat, critical), 24)
        combat.physical_noncritical.assert_called_once_with(30, 114, 7, 135, 40, 90, 9)
        combat.spell_noncritical.assert_called_once_with(20, 70, 3, 114, 110, 10, 90, 8)
        self.assertEqual([c.args[2:4] for c in critical.resolve.call_args_list], [(17, 50), (18, 75)])
        for call in critical.resolve.call_args_list:
            self.assertEqual(call.args[4:], ((7,), (10, 20, 30)))
            self.assertEqual(call.kwargs, dict(resistance=45, defending=(8,)))
        self.assertFalse(critical.landed)

    def test_immunity_zeroes_the_channel_after_critical_and_before_output_bonus(self):
        combat = SimpleNamespace(physical_noncritical=Mock(return_value=11),
                                 spell_noncritical=Mock(return_value=5))
        critical = Mock(landed=True)
        critical.resolve.side_effect = lambda combat, amount, *args, **kwargs: amount
        hit = SkillHit(level=90, luck=100, physical=DamagePart(30, 0, 100, 0, 9, 50),
                       spell=DamagePart(20, 0, 100, 0, 8, 75), output_bonus=5000)
        for channels, expected in (((False, True), 7), ((True, False), 16), ((False, False), None)):
            critical.reset_mock()
            self.assertEqual(hit.resolve(combat, critical, channels=channels), expected)
            self.assertEqual([call.args[2] for call in critical.resolve.call_args_list], [17, 18])
        critical.reset_mock()
        self.assertIsNone(hit.resolve(combat, critical, channels=None))
        critical.resolve.assert_not_called()
        combat.spell_noncritical.return_value = 0
        self.assertEqual(hit.resolve(combat, critical, channels=(False, True)), 0)

    def test_flat_damage_requires_neither_actor_stats_nor_a_roll(self):
        self.assertEqual(SkillHit(level=0, luck=100, flat=55, output_bonus=-5000).resolve(None, None), 27)
