"""Check the local combat archive without launching the gateway or a game client."""

import argparse
import json
from pathlib import Path

from configured_world import open_configured_world
from world_data import TableSet
from method_groups import GROUP_TABLES, METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS
from field_combat import melee_choices
from combat_effects import breaks_on_hit, resists_posture
from skill_catalog import AreaAction, SkillCatalog, UnsupportedAreaEvent, UnsupportedDirectHit
from skill_runtime import select_targets
from trial_combat import Crystal, STEP_SECONDS, TrialCombat
from verify_resource_app import check


def failure_site(error):
    """Group first failures by actual rejecting code, not variable resource IDs."""
    while error.__cause__ is not None and error.__cause__.__traceback__ is not None:
        error = error.__cause__
    trace = error.__traceback__
    while trace.tb_next is not None:
        trace = trace.tb_next
    code = trace.tb_frame.f_code
    return f'{Path(code.co_filename).name}:{code.co_name}:{trace.tb_lineno}'


def area_failure_detail(catalog, table, key, error):
    """Prefer the rejecting method even for linked actions and wrapped pools."""
    cause = error
    while cause is not None:
        if isinstance(cause, UnsupportedDirectHit):
            method = cause.method
            return {'direct_source': dict(method=method.key, frames=method.frames,
                                          mask=method.target_mask, mode=method.target_mode,
                                          operation=method.row[7], coefficients=method.row[33:35],
                                          triggers=cause.server)}
        if isinstance(cause, UnsupportedAreaEvent):
            source = dict(method=cause.method_key, trigger=cause.trigger)
            if cause.trigger[2] in ('20024', '20006'):
                method = cause.method
                starts, exits = method.triggers(20024), method.triggers(20006)
                pair = dict(starts=starts, exits=exits)
                if len(starts) != 1 or len(exits) != 1:
                    pair['result'] = 'not_one_to_one'
                elif starts[0][5:6] != exits[0][6:7]:
                    pair['result'] = 'different_group'
                else:
                    try:
                        catalog._paired_defense(method, starts[0])
                    except (ValueError, KeyError, IndexError) as error_detail:
                        pair.update(result='rejected', reason=str(error_detail))
                    else:
                        # Trait validation alone does not establish timing or dispatch.
                        pair['result'] = 'traits_valid'
                source['defense_pair'] = pair
            return {'area_sources': [source]}
        cause = cause.__cause__
    if table == 501:
        return {}
    reason = str(error)
    prefix = 'unsupported area trigger: '
    if not reason.startswith(prefix):
        return {}
    event_id = reason[len(prefix):]
    matches = [dict(method=m.key, trigger=e) for m in catalog[table, key].methods
               for e in m.events if e[0] == event_id]
    return {'area_sources': matches}


def audit_actions(manager, catalog, gaps=None):
    """Count complete action graphs, separately from methods and AI pools."""
    from collections import Counter
    from field_combat import SelfAction, SelfHeal, SkillLink, melee_action

    ghost = melee_action(catalog, 220, 12143, .25)
    check(isinstance(ghost, SelfAction) and [(s.frame, s.base, s.percent) for s in ghost.healing_steps]
          == [(f, 100, 100) for f in (0, 25, 50, 75)], ('locked self healing', ghost))
    direct_heals = []
    expected = {196: 694, 214: 692, 217: 696, 220: 889, 1362: 274, 1365: 287}
    families = {}
    kinds = Counter()
    for table, minimum in expected.items():
        keys = manager.table(table).by_key
        supported = 0
        for key in sorted(keys):
            direct = False
            try:
                definition = catalog[table, key]
                direct = (definition.group[23:24] == ("4",) and any(
                    m.row[7] == "1" and any(v not in ("", "0") for v in m.row[33:35])
                    and any(e[4] == "3" for e in m.triggers(10001)) for m in definition.methods))
                if direct:
                    direct_heals.append(key)
                action = melee_action(catalog, table, key, .25)
            except (ValueError, KeyError) as error:
                check(not direct, ("incomplete direct self-heal", table, key, str(error)))
                if gaps is not None:
                    reason = str(error)
                    gaps.append(dict(table=table, key=key, reason=reason, site=failure_site(error),
                                     **area_failure_detail(catalog, table, key, error)))
                continue
            if direct:
                source = action.source if isinstance(action, SkillLink) else action
                check(isinstance(source, SelfAction) and any(isinstance(step, SelfHeal) and step.percent
                      for step in source.healing_steps), ("missing direct self-heal", table, key))
            check(action.skill == key, ("wrong action", table, key, action.skill))
            kinds[type(action).__name__] += 1
            supported += 1
        check(supported >= minimum, ("action coverage", table, supported, minimum))
        families[table] = dict(compiled=supported, total=len(keys))
    check(kinds["NpcAnimation"] == 370, ("client-only methods", kinds["NpcAnimation"]))
    check(len(direct_heals) == 28, ("direct self-heal inventory", direct_heals))
    return dict(compiled=sum(kinds.values()), total=sum(f["total"] for f in families.values()),
                families=families, kinds=dict(kinds), direct_self_heals=direct_heals)


def audit_attack_pools(manager, catalog, gaps=None):
    """Require every method in each populated range, including rarely selected entries."""
    from collections import Counter
    from field_combat import attack_bands
    from skill_runtime import select_combo_slots

    kinds = Counter()
    unreachable = []
    pools = rejected = multi = 0
    for unit in manager.table(501).by_key:
        try:
            bands = attack_bands(catalog, unit, .25)
        except (KeyError, ValueError) as error:
            if gaps is not None:
                gaps.append(dict(table=501, key=unit, reason=str(error), site=failure_site(error),
                                 **area_failure_detail(catalog, 501, unit, error)))
            rejected += 1
            continue
        if unit == 73:
            check([(b.beyond, b.kind, [(c.weight, c.action.skill) for c in b.choices]) for b in bands] == [
                (0, 2, [(100, 6187), (50, 6185), (60, 6184), (40, 6186), (100, 6188)]),
                (2.5, 1, [(100, 6186)])], "transformed golden armor attack ranges")
        if unit == 1041:
            check(len(bands) == 1 and bands[0].kind == 3
                  and [(c.weight, c.action.skill) for c in bands[0].choices] ==
                  [(100, 12672), (70, 12673), (30, 12673)], "both choices use the second melee attack")
        if unit == 1455:
            check(len(bands) == 1 and bands[0].kind == 1
                  and [(c.weight, c.action.skill) for c in bands[0].choices] ==
                  [(30, 13912), (30, 13914), (40, 13915)], "mirror attack pool")
        if unit == 1184:
            check(len(bands) == 1 and bands[0].kind == 2
                  and [(c.weight, c.action.skill) for c in bands[0].choices] ==
                  [(100, 20109), (50, 20110), (50, 20110), (100, 20111)], "green face attack pool")
        if unit == 1042:
            check(len(bands) == 1 and bands[0].kind == 2
                  and [(c.weight, c.action.skill) for c in bands[0].choices] ==
                  [(100, 12672), (70, 12674), (70, 12675), (70, 12707)], "fire and thunder attack pool")
        if unit in (1045, 1046):
            check([(b.beyond, b.kind) for b in bands] == [(0, 3 if unit == 1045 else 2), (2.5, 1)],
                  ("ice and poison range", unit))
        if unit == 1051:
            check([(b.beyond, b.kind, [(c.weight, c.action.skill) for c in b.choices]) for b in bands] == [
                (0, 3, [(100, 12667), (40, 12667), (60, 12666)]), (5, 1, [(100, 12668)])],
                "blood array attack ranges")
        if unit in (1047, 1050):
            expected = ((100, 12662), (60, 12662), (40, 12663)) if unit == 1047 else (
                (100, 12662), (70, 12663), (100, 12665))
            check(len(bands) == 1 and bands[0].kind == (3 if unit == 1047 else 2)
                  and tuple((c.weight, c.action.skill) for c in bands[0].choices) == expected,
                  ("transformation pool", unit))
        if unit in (165, 747, 921):
            check([(b.beyond, b.kind) for b in bands] == [(0, 3), (.75, 1)],
                  ("freeze bands", unit))
            if unit == 921:
                check([(c.weight, c.action.skill) for c in bands[1].choices] ==
                      [(100, 10094), (50, 6115), (20, 6116), (30, 10091)], "configured freeze weights")
        if unit in (167, 749, 922, 923, 1383, 1384):
            check(len(bands) == 2 and bands[1].kind == 1
                  and any(c.action.skill in (8519, 10088) and c.action.frame == 115 for c in bands[1].choices),
                  ("delayed self heal in range band", unit))
        if unit in (649, 1032):
            expected = ((60, 6575), (40, 6574)) if unit == 649 else ((100, 12645), (60, 12658), (30, 12659))
            check(len(bands) == 1 and bands[0].kind == 3 and
                  tuple((c.weight, c.action.skill) for c in bands[0].choices) == expected,
                  ("collision threat pool", unit))
        if unit in (134, 135):
            expected = [[6246, 6244]] if unit == 134 else [[6246, 6244, 6245], [6245]]
            check([[choice.action.skill for choice in b.choices] for b in bands] == expected
                  and bands[0].choices[1].action.frame == 99, ("white tiger defense", unit))
        if unit in (239, 694):
            actual = [[choice.action.skill for choice in band.choices] for band in bands]
            check(actual == ([[10258, 10259]] if unit == 239 else [[10789], [10662, 10664]]),
                  ("scene player probes", unit, actual))
        if unit in (4, 213, 507, 532, 559, 705, 720, 721):
            from field_combat import NpcAnimation
            expected = {4: [6083], 213: [10201], 507: [10405, 10405], 532: [6040],
                        559: [10667], 705: [6040], 720: [6041], 721: [6041]}
            actions = [choice.action.skill for b in bands for choice in b.choices
                       if isinstance(choice.action, NpcAnimation)]
            check(actions == expected[unit], ("animation bands", unit, actions))
        if unit == 1535:
            check(len(bands) == 1 and bands[0].kind == 2
                  and [(c.weight, c.action.skill) for c in bands[0].choices] == [(100, 7501), (30, 7502), (80, 7517)],
                  "roar combo")
        if unit == 325:
            check([(b.beyond, b.kind, tuple(c.action.skill for c in b.choices)) for b in bands]
                  == [(0, 1, (12102,)), (1.25, 1, (12151,))], "ranged and melee distance bands")
        if unit == 393:
            check([(b.beyond, b.kind, tuple((c.weight, c.action.skill) for c in b.choices)) for b in bands]
                  == [(0, 1, ((80, 12377), (20, 12381))), (2.5, 1, ((80, 12381), (20, 12377)))],
                  "tyrant projectile selection")
        if unit in (375, 382):
            cutoff, close, distant = ((.75, (12222, 12223, 12219), 12219) if unit == 375 else
                                      (1.25, (12283, 12284, 12285, 12287), 12287))
            check([(b.beyond, b.kind, tuple(c.action.skill for c in b.choices)) for b in bands]
                  == [(0, 1, close), (cutoff, 1, (distant,))], ("projectile ray bands", unit))
        if unit in (551, 822):
            expected = ((10596,), (10592, 10591)) if unit == 551 else ((6695, 6693),)
            check(tuple(tuple(c.action.skill for c in band.choices) for band in bands) == expected,
                  ("ground attack bands", unit))
        pools += 1
        multi += len(bands) > 1
        for band in bands:
            kinds[band.kind] += 1
            weights = tuple(c.weight for c in band.choices)
            visited = set()
            histogram = Counter()
            for value in range(100):
                slots = select_combo_slots(band.kind, weights, lambda n: value)
                check(tuple(sorted(set(slots))) == slots, ("combo order", unit, value, slots))
                if unit == 1041:
                    check(tuple(band.choices[i].action.skill for i in slots) == (12672, 12673),
                          ("melee dispel combo", value, slots))
                if unit == 1455:
                    expected = 0 if value <= 30 else 1 if value <= 60 else 2
                    check(slots == (expected,), ("mirror slots", value, slots))
                if unit == 1184:
                    check(slots == ((0, 1, 2, 3) if value < 50 else (0, 3)), ("green face slots", value, slots))
                if unit == 1042:
                    expected = (12672, 12674, 12675, 12707) if value < 70 else (12672,)
                    check(tuple(band.choices[i].action.skill for i in slots) == expected,
                          ("fire and thunder slots", value, slots))
                if unit in (1045, 1046):
                    if band.kind == 1:
                        expected = (12703,)
                    elif band.kind == 3:
                        expected = (12677, 12701 if value < 40 else 12703 if value < 70 else 12702)
                    else:
                        expected = tuple(key for key, weight in ((12694, 100), (12705, 80), (12701, 70),
                                                                (12703, 60), (12702, 50)) if value < weight)
                    check(tuple(band.choices[i].action.skill for i in slots) == expected,
                          ("ice and poison slots", unit, value, slots))
                if unit in (1048, 1049, 1052):
                    options = {
                        1048: ((100, 12663), (70, 12689), (50, 12685), (60, 12663)),
                        1049: ((100, 12663), (80, 12665), (70, 12689), (50, 12685), (60, 12664)),
                        1052: ((60, 12689), (40, 12690), (100, 12685)),
                    }
                    check(band.kind == (4 if unit == 1052 else 2) and
                          tuple(band.choices[i].action.skill for i in slots) ==
                          tuple(key for chance, key in options[unit] if value < chance),
                          ("alias search pool", unit, value, slots))
                if unit in (1057, 1058, 1059):
                    if unit == 1057:
                        expected = (8860, 8867 if value < 50 else 8863, 8860)
                    elif unit == 1058:
                        expected = (8860, 8867 if value < 30 else 8868 if value < 60 else 8865, 8861)
                    else:
                        expected = (8861, 8866 if value < 40 else 8863 if value < 70 else 8868, 8867)
                    check(len(bands) == 1 and band.kind == 3
                          and tuple(band.choices[i].action.skill for i in slots) == expected,
                          ("water combo", unit, value, slots))
                if unit in (1054, 1055, 1056):
                    first = 12670 if unit == 1056 else 12669
                    if unit == 1054:
                        expected = (first, 12678 if value < 60 else 12690, 12665)
                    else:
                        choices = ((30, 12678), (70, 12670), (20, 12690)) if unit == 1055 else (
                            (60, 12678), (40, 12689))
                        expected = (first, *(key for chance, key in choices if value < chance), 12665)
                    check(tuple(band.choices[i].action.skill for i in slots) == expected,
                          ("scripted combo", unit, value, slots))
                if unit == 1053:
                    # Inspect the existing selector before cooldown and state filtering.
                    ids = tuple(band.choices[i].action.skill for i in slots)
                    check(len(bands) == 1 and band.kind == 5 and weights == (100, 50, 50, -100)
                          and ids == (12689, 12690 if value < 50 else 12669, 12665),
                          ("signed attack group", value, ids))
                visited.update(slots)
                histogram.update(slots)
            if band.kind == 1:
                # GetRand100 has 100 outcomes, even when configured weights sum to more.
                # Include equality at each cumulative threshold.
                total = covered = 0
                for i, weight in enumerate(weights):
                    total += weight
                    end = min(100, total + 1)
                    check(histogram[i] == end - covered, ("cumulative pool", unit, i, histogram))
                    covered = end
            for i in sorted(set(range(len(weights))) - visited):
                unreachable.append((unit, band.choices[i].action.skill))
    # Pool 414 reaches 120 after the first two cumulative weights (80 + 40).
    # The second band in each of 921 and 922 already starts with 100 for freeze (10094).
    check(unreachable == [(98, 10006), (414, 8201), (414, 8202),
                          (921, 6115), (921, 6116), (921, 10091), (922, 10088), (922, 10091)],
          ("unreachable configured entries", unreachable))
    check((pools, multi, kinds) == (529, 155, {1: 213, 2: 141, 3: 326, 4: 10, 5: 2}),
          ("attack pool coverage", pools, multi, kinds))
    return dict(compiled=pools, rejected=rejected, multiple_ranges=multi, bands=dict(kinds),
                unreachable=unreachable)


def audit_default_attacks(manager, catalog):
    """Check table 500 trigger 14 separately from the six skill tables and pool counts."""
    from collections import Counter
    from field_combat import default_attack_bands, typed_value, _draw_bands

    totals, compiled = Counter(), Counter()
    late = checked_rolls = 0
    for record in manager.table(500).records:
        row = record.cells
        slot = None
        for pos in range(2, min(len(row) - 3, 42), 4):
            if row[pos] in ("", "0"):
                break
            if row[pos] == "14":
                slot = pos
        if slot is None:
            continue
        raw = row[slot + 3]
        values = typed_value(raw, 4) if raw else ()
        kind = ("empty" if not values else "pool" if values[1] < 0 else
                "weighted" if len(values) > 2 else "single")
        totals[kind] += 1
        try:
            bands = default_attack_bands(catalog, raw, .25)
        except (KeyError, ValueError):
            continue
        compiled[kind] += 1
        late += slot != 2
        if kind == "pool":
            continue
        for roll in range(100):
            expected = next((key for i, key in enumerate(values[1::2], 1)
                             if sum(values[:2*i:2]) >= roll), None)
            draws = iter((roll,))
            picked = _draw_bands(bands, lambda limit: next(draws), None)
            check(tuple(a.skill for a in picked) == (() if expected is None else (expected,)),
                  ("default selection", row[1], roll, expected))
            checked_rolls += 1
    check(compiled["single"] >= 3310 and compiled["weighted"] >= 380 and compiled["pool"] >= 567
          and late >= 32 and checked_rolls == (compiled["single"] + compiled["weighted"]) * 100,
          ("default coverage", compiled, late, checked_rolls))
    return dict(total=totals, compiled=compiled, later_slots=late, rolls=checked_rolls)


def audit_transitions(manager, catalog):
    """Table 500 slots are distinct from the active attacks and combos above."""
    from field_combat import FightTransition

    report = {}
    for trigger in ("3", "5", "6", "18"):
        slots = supported = 0
        actions = {}
        for record in manager.table(500).records:
            cells = record.cells
            for pos in range(2, min(len(cells) - 3, 42), 4):
                if cells[pos] in ("", "0"):
                    break
                if cells[pos] != trigger:
                    continue
                slots += 1
                key = cells[pos+3]
                if key not in actions:
                    actions[key] = FightTransition.read(catalog, cells, pos, .25)
                if actions[key] is not None:
                    supported += 1
        skills = sorted({a.skill for a in actions.values() if a is not None})
        required = {"3": {6352, 6832, 10282, 9260, 9352, 9402, 12697, 12714, 12837, 12838, 12840}, "5": {6040, 7121, 12473, 12508},
                    "6": {8186, 8701, 11087}, "18": {6872, 7122, 10283}}[trigger]
        check(required.issubset(skills), ("fight transition", trigger, skills))
        report[trigger] = dict(total_slots=slots, compiled_slots=supported, skills=skills)
        if trigger == "5":
            payloads = sorted({a.skill for a in actions.values() if a and a.action})
            check(len(payloads) == 35 and {13000, 12718, 6209, 8102, 8167, 10904, 11190, 11203, 11207}.issubset(payloads),
                  ("entry tasks", payloads))
            report[trigger]["combat_tasks"] = payloads
    return report


def audit_contacts(manager, catalog):
    """Exercise single contacts at controlled power, separately from complete skill support."""
    totals = {}
    for table in (196, 214, 217, 220, 1362, 1365):
        report = dict(direct=0, composite_or_other=0, needs_context=0)
        for group in manager.table(table).records:
            definition = catalog[table, int(group.cells[1])]
            for method in definition.methods:
                try:
                    event = method.direct_hit()
                except ValueError:
                    report["composite_or_other"] += 1
                    continue
                values = [(method.row[i] or "0") for i in (31, 32, 33, 34)]
                if not all(s.isdecimal() for s in values):
                    report["needs_context"] += 1
                    continue
                base, melee, magic_base, spell = map(int, values)
                if (not (base or melee or magic_base or spell)
                        or not (event[3] or "0").isdecimal() or not (method.row[6] or "0").isdecimal()):
                    report["needs_context"] += 1
                    continue
                times = method.contact_timing().start(0)
                identity = (table, definition.key, method.key)
                check(times.releases == (int(event[3] or "0") * STEP_SECONDS,), identity)
                hit = method.contact_damage(level=100, luck=100, physical_power=100, spell_power=40,
                                            defense=0, resistance=0, physical_factor=3, spell_factor=3)
                check(hit.resolve(TrialCombat, None) == base + melee + (magic_base + 40) * spell // 100,
                      identity)
                report["direct"] += 1
        totals[table] = report
    return totals


def verify_recovery_terms(catalog):
    """A method can carry base/percent defaults without any server probe."""
    from field_combat import SelfAction, attack_bands
    near, far = attack_bands(catalog, 72, .25)
    shell, _, _, spray = (choice.action for choice in near.choices)
    check(isinstance(shell, SelfAction) and shell.skill == 6187 and spray.skill == 6186
          and far.choices[0].action == spray, "shell and spray selection")
    for action, end, times, cap in ((spray, 72, [13, 23, 33, 43, 53, 63], 5),
                                    (catalog.sequence(214, 8927, .25), 154, [53, 74, 98, 118], 4)):
        sequence = action.start(0, locked=(1, 0))
        stage, = sequence.stages
        check(sequence.ready_at == end * STEP_SECONDS
              and [round(at / STEP_SECONDS) for at in stage.times.releases] == times,
              ("visual phase duration", action.skill))
        hits = []
        actors = {1: Crystal((1, 0, 0), 0, 1000)}

        def receive(index, at, event, lock):
            hits.append((round(at / STEP_SECONDS), lock[0]))
            return True

        stage.advance((times[-1] - 1) * STEP_SECONDS, (0, 0, 0), 270, actors, receive)
        actors[2] = Crystal((2, 0, 0), 0, 1000)
        stage.advance(sequence.ready_at, (0, 0, 0), 270, actors, receive)
        check(hits == [(t, 1) for t in times[:cap]] + [(times[-1], 2)], ("recovery damage", action.skill, hits))
    return spray.skill, 8927


def verify_locked_sequence(catalog):
    """The first two probes select only the original target, the last sweeps the front."""
    combo = catalog.sequence(217, 10216, .25)
    try:
        combo.start(0, locked=None)
    except ValueError:
        pass
    else:
        raise AssertionError("locked contacts became area checks without a victim")
    for replaced in (False, True):
        actors = {i: Crystal((x, 0, 0), 0, 1000) for i, x in enumerate((-1, .5, 1, -1.2), 1)}
        first, last = combo.start(0, locked=(1, 0)).stages
        hits = []

        def receive(index, at, event, lock):
            hits.append((round(at / STEP_SECONDS), lock[0]))
            return True

        first.advance(15 * STEP_SECONDS, (0, 0, 0), 270, actors, receive)
        if replaced:
            actors[1].generation += 1
        first.advance(33 * STEP_SECONDS, (0, 0, 0), 270, actors, receive)
        last.advance(61 * STEP_SECONDS, (0, 0, 0), 270, actors, receive)
        expected = [(15, 1)] + ([] if replaced else [(33, 1)]) + [(61, 2), (61, 3)]
        check(hits == expected, ("locked sequence", replaced, hits))
    return combo.skill


def verify_area_events(catalog):
    """Real table examples with a deterministic, generation-aware hit sink."""
    pool = melee_choices(catalog, 26, 1)
    check([(entry.weight, entry.action.skill) for entry in pool] == [(60, 6110), (30, 6111), (10, 6112)],
          "turtle pool")
    slam = pool[-1].action
    check(isinstance(slam, AreaAction), "turtle slam routed to single target")
    for unit, skill, frames in ((10, 6014, (20,)), (20, 6092, (2, 12, 25, 37))):
        area = melee_choices(catalog, unit, 1)[-1].action
        check(isinstance(area, AreaAction) and area.skill == skill
              and area.timing.releases == tuple(i * STEP_SECONDS for i in frames), ("area pool", unit))
    origin = (0, 0, 0)
    actors = {i: Crystal((x, 0, 0), 0, 1000) for i, x in enumerate([1, 2, -2, 3, 4, 8], 1)}
    cast = slam.start(100)
    check(cast.times.ready_at == 100 + 41 * STEP_SECONDS, "slam recovery")
    accepted = []

    def receive(index, at, event, lock):
        if lock is None:
            accepted.append((at, int(event.unit[1])))
            return True
        if lock[0] == 2:
            return False
        accepted.append((at, lock))
        return True

    def advance(frame):
        return cast.advance(100 + frame * STEP_SECONDS, origin, 270, actors, receive)

    check(not advance(21) and not accepted, "early slam")
    split, impact = (100 + frame * STEP_SECONDS for frame in (22, 23))
    check(not advance(22) and accepted == [(split, 223)], "ground crack should not hit")
    check(not advance(23) and accepted == [(split, 223), (impact, (1, 0))], "blocked second hit")
    actors[2].generation += 1
    check(advance(30) and advance(31) and accepted == [(split, 223), (impact, (1, 0)), (impact, (4, 0))],
          ("stale generation, rear target or duplicate", accepted))
    report = {}
    for table, skill, frames, radii, expected in (
            (196, 6677, (12, 24, 36), (15, 15, 15), 100),
            (214, 8533, (30, 50, 70), (15, 20, 25), 350)):
        action = catalog.area(table, skill, 1)
        cast = action.start(0)
        check(cast.times.releases == tuple(frame * STEP_SECONDS for frame in frames)
              and tuple(e.radius for e in action.events) == radii, (skill, "frame geometry"))
        targets = {i: Crystal((x, 0, 0), 0, 2000) for i, x in enumerate([1, 18, 23], 1)}
        targets[1].health = 1
        hits = []

        def strike(index, at, event, lock):
            target = targets[lock[0]]
            hit = action.method.percentage_damage(level=100, luck=100, physical_power=100, spell_power=40,
                                                  defense=0, resistance=0, physical_factor=3, spell_factor=3)
            amount = hit.resolve(TrialCombat, None)
            check(amount == expected, (skill, "damage", amount))
            target.health = max(0, target.health - amount)
            hits.append((index, lock[0]))
            return True

        check(cast.advance(10, origin, 270, targets, strike), "late poll")
        check(hits == ([(0, 1)] if table == 196 else [(0, 1), (1, 2), (2, 2), (2, 3)]), (skill, hits))
        report[skill] = hits
    pool = melee_choices(catalog, 22, 1)
    check([(choice.weight, choice.action.skill) for choice in pool] == [(50, 6120), (30, 6121), (20, 6123)],
          "turtle charge pool")
    charge = pool[2].action
    check(pool[1].action.events[0].arc == 360 and charge.travel.mode == 4
          and charge.travel.speed == .3 and charge.timing.releases ==
          tuple(i * STEP_SECONDS for i in range(0, 25, 4)), "moving check times")
    try:
        charge.start(0)
    except ValueError:
        pass
    else:
        raise AssertionError("charge should require a lock")
    # The crane's second stage is an area attack. The interval is shorter
    # than the action, but method column 12 allows only one hit per target.
    crane = catalog.area(220, 14221, 1, slot=1)
    check(crane.travel.mode == 3 and crane.travel.stop == .8 and crane.travel.speed == .4,
          "crane travel")
    cast = crane.start(0)
    check(cast.times.releases == tuple(i * STEP_SECONDS for i in (0, 3, 6, 9)), "crane contact frames")
    targets = {i: Crystal((x, 0, 0), 0, 100) for i, x in enumerate((2, 8, 15), 1)}
    hits = []

    def accept(index, at, event, lock):
        hits.append((index, lock[0]))
        return True

    check(cast.advance(1, origin, 270, targets, accept,
                       pose_at=lambda at: ((round(at / STEP_SECONDS), 0, 0), 270)), "crane sweep")
    check(hits == [(0, 1), (1, 2), (3, 3)], ("moving target budget", hits))
    report[14221] = hits
    return report


def verify_target_shifts(catalog):
    source, target = (5., 4., 1.), (8., 3., 1.)
    methods = ((190, 2022, 20059), (190, 2022, 20188), (196, 7342, 61925),
               (220, 13489, 122559), (220, 13740, 123275), (220, 14095, 124019),
               (1362, 20460, 200758))
    for table, key, method in methods:
        definition = catalog[table, key]
        shift = definition.methods[definition.slot(method)].target_shift()
        check(shift.endpoint(source, target, 0, .25) == (5., 3., 1.), ("transfer", key, method))
    ring = catalog[193, 3097].methods[0].target_shift()
    check(ring.endpoint(source, target, 0, .25) == (5.5, 3., 1.), "ring pull")
    for table, key, yards in ((193, 3106, 2), (193, 3105, 1), (184, 4026, 2), (184, 4076, 1),
                              (196, 6112, 2), (196, 6123, 6)):
        shifts = [m.target_shift() for m in catalog[table, key].methods if m.row[16] in ("3", "4")]
        check(shifts and all(s.mode == "push" and s.yards == yards for s in shifts), ("push", key))
    for key in (14065, 14160):
        shift = catalog[220, key].methods[0].target_shift()
        posture = shift.push_posture(0, .04, .25, .16)
        check((posture.kind, posture.first, posture.second, posture.until) == (4, 10, 25, .6),
              ("push and knockdown", key))
    check(catalog[193, 3026].methods[0].target_shift() is None, "moved victim on self teleport")
    return {"source_methods": len(methods), "area_skills": 1, "push_skills": 8}


def verify_taunt_recipients(catalog):
    from combat_effects import taunt_child
    child = taunt_child(catalog.manager, 5001)
    check(child[1:6] == ('15001', '5', '1417', '', '1327'), 'taunt duration, trait and particle')
    # 8052 shares the state ID, but neither hostile recipient bit.
    friendly, = catalog[214, 8052].methods
    check(friendly.row[19:22] == ('5001', '100', '0') and friendly.target_mask == 1537
          and not any(friendly.allows_hostile(player=p) for p in (True, False)), '8052 recipient mask')


def verify_paired_defense(tables, catalog):
    from dataclasses import replace
    from field_combat import melee_action
    from combat_effects import SelfState
    from types import SimpleNamespace
    verify_taunt_recipients(catalog)
    for table, skills in ((196, (*range(6417, 6425), 6434, 6446, 6636)),
                          (214, (8289, 8290, 8304, 8331, 8347, 8348))):
        for skill in skills:
            definition = catalog[table, skill]
            method, = definition.methods
            check(method.row[19:22] == ('5001', '100', '0')
                  and method.target_mask == (88 if skill in (6417, 6420, 6636) else 72)
                  and all(method.allows_hostile(player=p) for p in (True, False)),
                  ('hostile taunt recipients', table, skill))
            bound = replace(definition, methods=(method.bind_entry_source(),))
            area = catalog._area(bound, 0, .25, allow_locked=False, npc_source=True)
            check(area.events and all(not e.non_contact and e.self_state is None
                  and e.contact_defense == SelfState(5002, 5, 0, 0, 15002) for e in area.events),
                  ('contact-only defense', table, skill))
            # Exercise the actual probe budget, not the tooltip's stated cap.
            cast = area.start(100)
            targets = {i: SimpleNamespace(auto_id=i, generation=1, health=100, size=0, position=(1, 0, 0))
                       for i in range(area.limit + 2, 0, -1)}
            seen = []

            def contact(index, at, event, lock):
                seen.append(lock[0])
                if lock[0] == 1:
                    return None  # rejected BeHit
                return len(seen) != 2  # defer the first eligible recipient once

            for now in (101, 102, 103):
                cast.advance(now, (0, 0, 0), 0, targets, contact, count_successes=True)
            check(seen == [1, 2, *range(2, area.limit + 2)] and area.repeats == 1
                  and cast.counts == {(i, 1): 1 for i in range(2, area.limit + 2)},
                  ('taunt probe rejection, retry and cap', table, skill, seen, cast.counts))
    # Exercise the real attribute child rather than trusting the tooltip or timer alone.
    from combat_effects import incoming_bonus, live_effects
    combat = SimpleNamespace(manager=catalog.manager, effects_by_group={})
    npc = Crystal((0, 0, 0), 1, 10000)
    defense = area.events[0].contact_defense

    def reduction(at):
        return incoming_bonus(combat, live_effects(npc.effects, at), {})

    check(reduction(100) == 0, 'defense before application')
    npc.add_self_state(combat, defense, 100)
    check(reduction(100) == reduction(104.96) == -1000 and reduction(105) == 0,
          'contact defense five-second boundary')
    npc.add_self_state(combat, defense, 110)
    npc.add_self_state(combat, defense, 114)
    check(reduction(114) == reduction(118.96) == -1000 and reduction(119) == 0,
          'contact defense refresh without stacking')
    check(incoming_bonus(combat, {}, live_effects(npc.effects, 115)) == 0,
          'contact defense must not change outgoing damage')
    action = melee_action(catalog, 220, 12052, .25)
    start, travel, first, second, finish = action.events
    check(action.timing.releases == (0, 1.16, 1.44, 1.8, 1.96)
          and start.non_contact and finish.non_contact and not first.non_contact and not second.non_contact
          and travel.trigger[2] == '10007', 'paired defense timeline')
    state = start.self_state
    check(state.group == 2735 and state.seconds == 1.96, 'paired defense interval')
    effects = {state.group: (0, state.seconds)}
    check(resists_posture(tables, effects, 1.8) and not resists_posture(tables, effects, 1.96),
          'paired defense posture window')
    finish.dispel.apply(tables, effects)
    check(not effects, 'paired defense exit')
    for bad in (('5', '20006', '0', '0', '0', '2735'), ('4', '20006', '0', '0', '0', '20002')):
        altered = (finish.trigger[0], *bad, *finish.trigger[7:])
        method = replace(action.method, events=tuple(altered if e == finish.trigger else e for e in action.method.events))
        try:
            catalog._paired_defense(method, start.trigger)
        except ValueError:
            continue
        raise AssertionError(('accepted unmatched exit', bad))
    action6288 = melee_action(catalog, 196, 6288, .25)
    check([e.trigger[2] for e in action6288.events] == ['20024', '10001', '10010', '10002', '20006']
          and action6288.timing.releases == tuple(f * .04 for f in (0, 58, 59, 59, 82))
          and [e.non_contact for e in action6288.events] == [True, False, True, True, True]
          and action6288.events[2].line and action6288.events[3].unit[3] == '0', '6288 event order')
    mixed = catalog[196, 6288].methods[0]
    defense = catalog._paired_defense(mixed, mixed.triggers(20024)[0])
    check(defense.group == state.group and mixed.frames == 82 and mixed.triggers(10002)[0][4] == '660',
          '6288 mixed defense and ground line')
    return dict(skill=action.skill, group=state.group, duration=state.seconds)


def verify_state_traits(tables):
    immune, broken = set(), set()
    for group in tables.manager.table(205).by_key:
        if breaks_on_hit(tables, group):
            broken.add(group)
        if resists_posture(tables, {group: (1, 1)}, 0):
            immune.add(group)
    check({102, 12003, 13513, 13588, 7517} <= immune, "missing posture trait")
    check(102 in broken and not broken.intersection({12003, 7517}), "break-on-damage states")
    return dict(posture_immune=len(immune), break_on_hit=len(broken), both=len(immune & broken))


def verify(archive, *, gaps=None):
    mount, _ = open_configured_world(archive, ("mb",), service="world")
    with mount as resources:
        tables = TableSet.load(resources, "mb", (*METHOD_GROUP_INPUTS, *METHOD_UNIT_INPUTS,
                                                   23, 27, 33, 82, 83, 88, 92, 149, 203, 204, 205, 208, 306, 377, 500, 501, 502, 505, 605, 608))
        manager = tables.manager
    catalog = SkillCatalog(manager)
    counts = {}
    for table in GROUP_TABLES:
        skills = methods = events = 0
        for group in manager.table(table).records:
            definition = catalog[table, int(group.cells[1])]
            check(definition.group == group.cells, (table, group.cells[1], "different group"))
            skills += 1
            methods += len(definition.methods)
            for method in definition.methods:
                check(method.key == int(method.row[1]), (table, definition.key, method.key))
                events += len(method.events)
        counts[table] = dict(skills=skills, methods=methods, events=events)

    def contact(method, frame, duration, expected):
        times = method.contact_timing().start(0)
        check(times.ready_at == duration * STEP_SECONDS and times.releases == (frame * STEP_SECONDS,),
              (method.key, times))
        check(not list(times.due((frame - 1) * STEP_SECONDS, 0)), "early impact")
        check(list(times.due(frame * STEP_SECONDS, 0)) == [(0, frame * STEP_SECONDS)], "missed impact")
        hit = method.direct_hit()
        origin = (0, 0, 0)
        enemy = Crystal((1, 0, 0), 1, 500)
        targets = select_targets([(42, enemy)], origin, radius=int(hit[5]), yaw=270, half_angle=int(hit[7]),
                                 limit=int(method.row[11]))
        check(targets == [(42, 0)], ("contact target", method.key))
        # Controlled power and zero defense isolate the table percentages.
        strike = method.contact_damage(level=100, luck=100, physical_power=100, spell_power=40,
                                       defense=0, resistance=0, physical_factor=3, spell_factor=3)
        amount = strike.resolve(TrialCombat, None)
        check(amount == expected, (method.key, expected, amount))
        return amount

    boss, = catalog[196, 6088].methods
    marshal, = catalog[1362, 20001].methods
    mount = catalog[214, 8001]
    check(mount.status_jump(0, ()) is None, "unexpected status branch")
    branch = mount.status_jump(0, {1})
    check(branch == 1 and mount.methods[branch].key == 80005, "downed target branch")
    # Test the other method explicitly. A failed jump alone does not select it.
    plain = mount.methods[mount.slot(80004)]
    hits = {"boss": contact(boss, 11, 24, 200), "mixed": contact(marshal, 15, 38, 140),
            "mount": contact(plain, 8, 27, 50), "mount_down": contact(mount.methods[branch], 8, 27, 100)}
    for key in (6112, 6123):
        try:
            catalog[196, key].methods[0].direct_hit()
        except ValueError:
            continue
        raise AssertionError(f"composite skill {key} must not be treated as one direct hit")
    return {"paired_defense": verify_paired_defense(tables, catalog),
            "families": counts, "direct_damage": hits, "contact_methods": audit_contacts(manager, catalog),
            "actions": audit_actions(manager, catalog, gaps),
            "attack_pools": audit_attack_pools(manager, catalog, gaps),
            "default_attacks": audit_default_attacks(manager, catalog),
            "fight_transitions": audit_transitions(manager, catalog),
            "recovery_terms": verify_recovery_terms(catalog),
            "locked_sequence": verify_locked_sequence(catalog),
            "area_events": verify_area_events(catalog), "states": verify_state_traits(tables),
            "target_shifts": verify_target_shifts(catalog)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--gaps", action="store_true",
                        help="include the first compilation error for each rejected skill and pool")
    args = parser.parse_args()
    failures = [] if args.gaps else None
    report = verify(args.archive, gaps=failures)
    if args.gaps:
        from collections import Counter
        report["gaps"] = failures
        report["gap_sites"] = {kind: Counter(g['site'] for g in failures if (g['table'] == 501) == pool).most_common()
                               for kind, pool in [('actions', False), ('attack_pools', True)]}
    print(json.dumps(report))
