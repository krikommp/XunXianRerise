import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pathlib import Path
import sys

import gateway_sight as sight

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in (
    'batch1-table-reader', 'batch2-table-loader', 'area-entry-registration', 'area-resource-query', 'startup-config')]
sys.path.insert(0, str(ROOT.parents[3]))


class SightTests(unittest.TestCase):
    def test_full_window_retries_exit_once(self):
        from native_gateway_server import GatewayPeerSession
        from gateway_sight_sync import refresh_sight
        peer = GatewayPeerSession(('localhost', 1), 1, 1, 'test', 1, 1, 'test', b'', 1, 1)
        peer.position_xyz = (0, 0, 0)
        peer.preview_visible[12] = 'still'
        sender = peer.senders[0] = SimpleNamespace(next_sequence=1, base=0, window=1)
        sent = []
        world = SimpleNamespace(refresh_objects={})

        def refresh():
            return refresh_sight(world, [peer], 5, lambda _, packet: sent.append(packet), None)

        self.assertTrue(refresh())
        self.assertIn(12, peer.preview_visible)
        self.assertFalse(sent)
        sender.base = 1
        self.assertFalse(refresh())
        self.assertFalse(peer.preview_visible)
        self.assertFalse(refresh())
        self.assertEqual(len(sent), 1)

    def test_entry_and_refresh(self):
        a = SimpleNamespace(character_id=1, position_xyz=(0, 100, 0))
        b = SimpleNamespace(character_id=2, position_xyz=(3, 0, 4))
        obj = {'position_xz': (-5, 0)}
        world = SimpleNamespace(player_auto_ids={1: 11, 2: 12}, refresh_objects={21: obj})
        self.assertEqual(list(sight.nearby(world, [a, b], 5)),
                         [(a, {12: b}, {21: obj}), (b, {11: a}, {})])
        self.assertEqual(list(sight.nearby(world, [a], 5, entry=(b, (-10, 0, 0)))),
                         [(b, {}, {21: obj})])
        self.assertEqual(list(sight.nearby(world, [], 5)), [])

    @unittest.skipUnless(sight._query, 'build world-sight --release for native comparison')
    def test_native_matches_python(self):
        rng = random.Random(42)
        points = [(rng.uniform(-20, 20), rng.uniform(-20, 20)) for _ in range(137)]
        for count in (1, 7, 8, 9, 137):
            peers = [SimpleNamespace(character_id=i, position_xyz=(x, 0, z))
                     for i, (x, z) in enumerate(points[:23])]
            world = SimpleNamespace(player_auto_ids=dict(enumerate(range(23))),
                                    refresh_objects={i: {'position_xz': xz}
                                                     for i, xz in enumerate(points[:count])})
            actual = list(sight.nearby(world, peers, 10.5))
            with patch.object(sight, '_query', None):
                self.assertEqual(actual, list(sight.nearby(world, peers, 10.5)))
