"""Offline sensitivity check only; never changes the accepted catalog."""
import math
import sys
from types import SimpleNamespace
from pathlib import Path

from configured_world import open_configured_world
from world_data import TableSet
from method_groups import METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS
from field_combat import attack_bands
import skill_catalog


class Ground2DExperiment(skill_catalog.SkillCatalog):
    def __init__(self, manager, *, source_flying, target_flying):
        super().__init__(manager)
        # A missing flight observation must not be treated as grounded.
        self.ground_pair = source_flying is False and target_flying is False

    def _area_terrain(self, event, npc):
        # Only the validation view changes. AreaEvent retains the full source row.
        if self.ground_pair and npc and event[4] == '1' and len(event) > 8:
            event = (*event[:8], '0', *event[9:])
        return skill_catalog._terrain_bypass(event, npc)


def ground_scope_filter(source, flying_at):
    """Offline 2D subset only. Unsupported pairs are not evidence of a miss."""
    def eligible(event, due, target):
        row = event.trigger
        if row[2] != '10001' or row[4] != '1' or len(row) <= 8 or row[8] in ('', '0'):
            return True
        return flying_at(source, due) is False and flying_at(target, due) is False
    return eligible


def scan(manager, catalog):
    result = {}
    for key in manager.table(501).by_key:
        try:
            bands = attack_bands(catalog, key, .25)
        except ValueError as error:
            result[key] = str(error)
        else:
            result[key] = [(b.beyond, b.kind, [(c.weight, c.action.skill) for c in b.choices]) for b in bands]
    return result


def verify_resource_scopes(catalog):
    """Replay real method timings and recipients, without simulating damage."""
    def replay(action, points, expected, scope_at=None):
        actors = {i: SimpleNamespace(position=point, generation=1, size=0, health=100)
                  for i, point in enumerate(points, 1)}
        hits = []

        def accept(index, due, event, lock):
            hits.append((round(due, 4), lock[0]))
            return True

        cast = action.start(0)
        done = cast.advance(action.timing.duration, (0, 0, 0), 0, actors, accept, scope_at=scope_at)
        if not done or hits != expected:
            raise AssertionError((action.skill, done, hits, expected))
        print('contact replay', action.skill, hits)

    fire = attack_bands(catalog, 286, .25)[0].choices[0].action
    if fire.skill != 10294:
        raise AssertionError(('unexpected pool 286 opener', fire.skill))
    points = [(0, 0, -3), (0, 0, 2), (0, .375, -2), (0, .376, -2), (0, 0, -3.01)]
    replay(fire, points, [(2.88, 1), (2.88, 3)],
           lambda event, due, obj: skill_catalog.ScopePose(False, obj.position[1] != 0, .25, 0, None, False))
    prison = catalog.area(196, 6739, .25, slot=0, npc_threat=True)
    if prison.method.row[19:21] != ('3576', '100'):
        raise AssertionError(('water prison state', prison.method.row[19:21]))
    replay(prison, [(0, 0, 10), (0, 0, -10.01)], [(.64, 1)])
    laser = catalog.area(217, 11268, .25, slot=2, npc_threat=True)
    angles = (60, 30, 0, 330, 300)
    if tuple(e.rotation for e in laser.events) != angles:
        raise AssertionError('laser sweep order')
    rays = [(-10 * math.sin(a), 0, -10 * math.cos(a)) for a in map(math.radians, angles)]
    replay(laser, rays, [(.36, 1), (.84, 2), (1.08, 3), (1.48, 4), (1.8, 5)])
    # A coincident actor is eligible for every direction but can be hit only once.
    replay(laser, [(0, 0, 0)], [(.36, 1)])


def compare(archive):
    mount, _ = open_configured_world(archive, ('mb',), service='world')
    with mount as resources:
        manager = TableSet.load(resources, 'mb', (*METHOD_GROUP_INPUTS, *METHOD_UNIT_INPUTS,
            23, 27, 33, 82, 83, 88, 92, 149, 203, 204, 205, 208, 306, 377, 500, 501, 502, 505, 605, 608)).manager
    baseline = scan(manager, skill_catalog.SkillCatalog(manager))
    catalog = Ground2DExperiment(manager, source_flying=False, target_flying=False)
    experiment = scan(manager, catalog)
    verify_resource_scopes(catalog)
    for label, rows in [('baseline', baseline), ('hypothesis only', experiment)]:
        print(label, sum(isinstance(row, list) for row in rows.values()))
    for key, before in baseline.items():
        after = experiment[key]
        if before != after and (isinstance(before, list) or isinstance(after, list)):
            print(key, before, '=>', after)


if __name__ == '__main__':
    compare(Path(sys.argv[1]))
