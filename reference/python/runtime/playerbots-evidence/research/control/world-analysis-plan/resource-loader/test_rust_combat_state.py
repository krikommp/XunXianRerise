import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in (
    'batch1-table-reader', 'batch2-table-loader', 'area-entry-registration', 'area-resource-query', 'startup-config')]
sys.path.insert(0, str(ROOT.parents[3]))

import rust_combat_state as rules
from native_gateway_server import NativeGatewayServer as Gateway
from combat_state import SentryFight, SummonedSoldier, TrialCast
from trial_combat import Crystal
from field_combat import percentage_hate


class CombatRules(unittest.TestCase):
    def test_zipapp(self):
        import shutil
        import subprocess
        from tempfile import TemporaryDirectory
        from build_resource_app import build

        check = '''import sys
sys.path.insert(0, sys.argv[1])
import native_gateway_server as gateway, rust_combat_state as rules
assert bool(rules._native) == bool(int(sys.argv[2]))
assert rules.next_serial(99, {100, 1}) == (2, 2)
assert gateway.percentage_hate(15, -50) == 8
'''
        with TemporaryDirectory() as tmp:
            app = Path(tmp) / 'world.pyz'
            build(app)
            command = [sys.executable, '-I', '-c', check, str(app)]
            subprocess.run(command + ['0'], check=True)
            if rules._native:
                shutil.copy(rules._native._name, tmp)
                subprocess.run(command + ['1'], check=True)

    def test_retry_preserves_head_and_future_deadline(self):
        from combat_state import TrialImpact
        peer = NS(trial_impacts=rules.ImpactQueue())
        first, second, future = [TrialImpact(t, k, 1, 1) for t, k in [(1, 1), (1, 2), (3, 1)]]
        for hit in (future, second, first):
            peer.trial_impacts.append(hit)
        resolve = Mock(side_effect=[False, True, True])
        server = NS(_resolve_trial_impact=resolve)
        Gateway._poll_trial_impacts(server, peer, None, 1)
        self.assertIs(peer.trial_impacts[0], first)
        self.assertEqual(len(peer.trial_impacts), 3)
        Gateway._poll_trial_impacts(server, peer, None, 2)
        self.assertEqual([c.args[2] for c in resolve.call_args_list], [first, first, second])
        self.assertEqual(peer.trial_impacts, [future])

    def test_impact_queue(self):
        import heapq
        from combat_state import TrialImpact
        rng = random.Random(432)
        queue = rules.ImpactQueue()
        expected = []
        for i in range(2000):
            if expected and rng.random() < .47:
                self.assertIs(queue[0], expected[0])
                self.assertIs(queue.pop_first(), heapq.heappop(expected))
            else:
                hit = TrialImpact(*(rng.randrange(2) for _ in range(4)), luck=i)
                queue.append(hit)
                heapq.heappush(expected, hit)
        self.assertEqual([h.luck for h in queue], [h.luck for h in expected])
        while expected:
            self.assertIs(queue.pop_first(), heapq.heappop(expected))
        queue.append(hit)
        queue.clear()
        self.assertEqual(queue, [])
        with self.assertRaises(IndexError):
            queue.pop_first()
        queue.append(hit)
        self.assertIs(queue.pop_first(), hit)

    def test_schedule(self):
        fields = [NS(due=t) for t in (4, 2, 2)]
        self.assertEqual(rules.next_field(fields, 1.875, None, .125), (1, 2, True))
        self.assertEqual(rules.next_field(fields, 3, 2.125, .125), (1, 2, False))
        self.assertEqual(rules.next_field(fields, 1, None, .125), (1, 2, False))
        stale = NS(due=8, generation=1)
        live = NS(due=9, generation=2)
        fight = NS(fields=[live, stale])
        Gateway._poll_sentry_fields(None, None, 1, NS(generation=2, health=1), fight, 0)
        self.assertEqual(fight.fields, [live])

    def test_shared_slots(self):
        player = NS(state_cursor=98, sword_state=(0, 99), seal_group=1, seal_serial=100,
                    self_group=1, self_serial=1, timed_buffs={1: (2, 100)})
        self.assertEqual(Gateway._state_slot(player), 3)
        player.timed_buffs = {i: (i, 100) for i in range(1, 101)}
        player.state_cursor = 0
        self.assertIsNone(Gateway._state_slot(player, required=False))
        self.assertEqual(player.state_cursor, 100)
        with self.assertRaisesRegex(ValueError, 'player state table full'):
            Gateway._state_slot(player)
        npc = NS(effect_serial=63, effects={2: (64, 0)}, cycles={1: NS(serial=65)})
        self.assertEqual(Crystal.next_serial(npc), 66)
        soldier = SummonedSoldier(1, 100, serial=99, effects={1: (100, 0)})
        self.assertTrue(soldier._store(1, 99))
        self.assertEqual(soldier.effects, {1: (1, 99)})
        soldier.effects = dict(player.timed_buffs)
        self.assertFalse(soldier._store(2, 999))
        self.assertEqual(soldier.effects, player.timed_buffs)

    def test_changes_and_selection(self):
        fight = SentryFight(targets={(i,): 15 for i in range(24)})
        change = Gateway._change_sentry_threat
        change(fight, (24,), 5, True, scene_players=True)
        self.assertNotIn((24,), fight.targets)
        change(fight, (24,), 1, False, scene_players=True)
        change(fight, (25,), 100, False, scene_players=True)
        self.assertEqual(len(fight.targets), 25)
        change(fight, (0,), -50, True)
        self.assertEqual(fight.targets[(0,)], 8)
        self.assertEqual(percentage_hate(1 << 30, 2), (1 << 30) - 21474836)
        fight.taunt, fight.taunt_group = (24,), 5001
        effects = {5001: (1, 10), 5002: (2, 20)}
        self.assertEqual(fight.select_threat_target(effects, 9), (24,))
        self.assertEqual(fight.select_threat_target(effects, 10), (1,))
        self.assertEqual((fight.taunt, fight.taunt_group), (None, None))

    def test_finish(self):
        cast = NS(contact_end_at=0, start_at=5, lucky=True, cast_skip=1)
        self.assertEqual(TrialCast.finish_at(cast, None, 2, None), 2)
        cast.contact_end_at = None
        self.assertEqual(TrialCast.finish_at(cast, NS(recovery_delay=lambda lucky: 4), 2, 7), 8)
        self.assertEqual(TrialCast.finish_at(cast, NS(recovery_delay=lambda lucky: 0), 2, 7), 7)

    @unittest.skipUnless(rules._native, 'requires combat-state release library')
    def test_native_calls(self):
        with patch.object(rules, '_native', Mock(wraps=rules._native)) as lib:
            self.test_shared_slots()
            self.test_changes_and_selection()
            self.test_finish()
            self.test_schedule()
            self.test_impact_queue()
            lib.combat_heap_v1.assert_called()
            lib.combat_field_v1.assert_called()
            self.assertGreaterEqual(lib.combat_serial_v1.call_count, 6)
            lib.combat_select_v1.assert_called()
            lib.combat_change_v1.assert_called()
            lib.combat_finish_v1.assert_called()

    @unittest.skipUnless(rules._native, 'requires combat-state release library')
    def test_reference(self):
        rng = random.Random(319)
        for _ in range(1000):
            slots = rng.randrange(101), set(rng.sample(range(1, 101), rng.randrange(101)))
            scores = {i: rng.randrange(10) for i in range(rng.randrange(1, 26))}
            target = scores, rng.randrange(26), (1, rng.randrange(10)), 5
            delta = rng.randrange(2**32), rng.randrange(-1000, 1001)
            timing = 5, rng.choice((None, 0, 8)), 2, rng.random()*10, rng.random(), 12

            fields = [NS(due=value) for value in scores.values()]
            before = rng.choice([None, 4, 5, 6])

            def run():
                return (rules.next_serial(*slots), rules.select_threat(*target),
                        percentage_hate(*delta), rules.finish_at(*timing), rules.next_field(fields, 5, before, .125))

            native = run()
            with patch.object(rules, '_native', None):
                self.assertEqual(native, run())
