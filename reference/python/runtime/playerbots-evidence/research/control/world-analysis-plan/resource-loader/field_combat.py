"""Ordinary melee encounters in the Fox Slope refresh set of scene 80."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
import secrets
import struct
from rust_combat_state import percentage_hate

from read_table import parse_float, parse_int, typed_value
from combat_critical import CriticalRoll, npc_chances
from resident_world_clock import LOGIC_STEP_MS
from skill_runtime import SkillTiming, as_f32, select_combo_slots, trigger_frames
from method_groups import method_unit
from skill_catalog import SkillCatalog, SkillMethod, BranchStep, MethodJump, AreaAction, AreaEvent, BranchAction, ContactAction, ProjectileAction, SkillSequence
from combat_effects import AreaCountdown, StateDispel, StateCounter, SelfState, TimedShield, adjusted_mana_cost, cast_state_groups, extra_hits, live_bases, live_effects, modifier, primary_rate_delta, primary_stat, resists_effect, spell_resistance, trait_values
from equipment_runtime import flat_equipment_attributes
from gateway_world_entry import encode_player_attribute
from player_save_codec import read_player_attributes, set_dead_area, update_player_attribute, update_player_attributes


FIELD_TABLES = (27, 49, 56, 57, 196, 197, 198, 501, 502, 505, 92, 149, 377, 605, 608, 756)
FOX_SENTRY_TEMPLATES = (25123, 25124, 25133)
MONEY = 0xFF01
PRACTICE_SPAWN = (662.0, 348.68, 469.0)
PRACTICE_SENTRIES = ((25124, 662, 472), (25123, 657, 471), (25133, 665, 467))


# The template determines the client model and its ordinary skill pool.
TRAINING_COUNTERS = {"反击陪练": 25124, "连击陪练": 9049, "击退陪练": 2298, "组合陪练": 7396}

# Leave the single dummy isolated from the seven-target area test.
TRAINING_STATIONS = (
    ("练功木桩", 659, 466), ("反击陪练", 655, 470),
    ("群攻·中", 668, 472), ("群攻·一", 667, 472), ("群攻·二", 669, 472),
    ("群攻·三", 667.5, 471), ("群攻·四", 668.5, 471),
    ("群攻·五", 667.5, 473), ("群攻·六", 668.5, 473),
    ("驱散陪练", 667, 464), ("连击陪练", 655, 466), ("击退陪练", 655, 474),
    *((f"直线·{label}", 663 + i, 469) for i, label in enumerate("一二三四五六七")),
    ("组合陪练", 655, 462),
)


def place_practice_sentries(scene, objects, manager, *, training=False):
    """Add opt-in opponents after the original Buzhoushan refresh has finished."""
    from refresh_marker_navigation import resolve_refresh_marker

    if scene.entry.scene_id != 133:
        raise ValueError("practice placement requires Buzhoushan")
    placements = PRACTICE_SENTRIES + (tuple((35407, x, z) for _, x, z in TRAINING_STATIONS) if training else ())
    if training:
        placements += ((6114, 662, 465),)
    for index, (template, x, z) in enumerate(placements, 1):
        # Reserve negative source lines so no natural refresh can be shadowed.
        marker = dict(position=(x, PRACTICE_SPAWN[1], z), yaw_raw="0", alias=f"practice_{template}_{index}")
        arguments = dict(template_id=template, distance=0)
        attempt = dict(source_marker=marker, arguments=arguments, selected_marker_ordinal=0,
                       marker_navigation=resolve_refresh_marker(scene.navigation, arguments, marker))
        dispatch = dict(refresh_kind="npc", area_id=243, refresh_key=-index)
        record = dict(physical_line=-index, fixed_respawn_seconds=20)
        result = objects.initialize_attempt(dispatch, record, attempt, 0, manager, None,
                                            navigation_bundle=scene.navigation)
        if result["state"] != "initialized":
            raise ValueError(f"practice placement failed for {template}: {result['state']}")
        obj = result["object"]
        if template == 6114:
            state = manager.table(205).row(16303).cells
            effect = manager.table(204).row(parse_int(state[3])).cells
            obj["practice_restore"] = parse_int(effect[14]), parse_int(effect[15])
        elif template == 35407:
            name = TRAINING_STATIONS[index - len(PRACTICE_SENTRIES) - 1][0]
            obj.update(training_dummy=True, practice_counter=name in TRAINING_COUNTERS,
                       practice_template=TRAINING_COUNTERS.get(name, 25124),
                       practice_dispel=name == "驱散陪练", npc_name=name)
        else:
            obj["practice_sentry"] = True


def revive_at_portal(combat, save):
    """Relive(0) restores HP, MP and stamina to one fifth, independently of their old values."""
    attrs = read_player_attributes(save)
    if attrs.get(7) != 0 or attrs.get(1) not in combat.levels:
        raise ValueError("not a fallen starter")
    hp, stamina = combat._vital_limits(save, attrs)
    gear = flat_equipment_attributes(combat, save)
    mana = 0 if attrs.get(33) == 2 or attrs[42] == 10 else 10 * (attrs[5] + gear[2]) + attrs.get(13, 0)
    values = {7: max(1, hp // 5), 8: mana // 5, 10: stamina // 5}
    changes = {i: value for i, value in values.items() if attrs.get(i, 0) != value}
    restored = set_dead_area(update_player_attributes(save, changes), 0)
    return restored, changes, hp, mana


@dataclass(frozen=True)
class NpcAnimation:
    """One timed method whose events are all filtered out by the server loader."""
    skill: int
    mode: int
    frames: int
    flags: int
    distance: float
    minimum: float = field(default=0, kw_only=True)
    can_position: bool = field(default=False, kw_only=True)

    @property
    def reach(self):
        return self.distance if self.mode == 1 else 0

    def in_range(self, distance, caster_size, target_size):
        return NpcCastRange(self.minimum, self.reach, self.can_position).side(distance, caster_size, target_size) == 0

    @classmethod
    def read(cls, definition, metres_per_yard, *, death=False):
        method, = definition.methods
        group, row = definition.group, method.row
        # A pure animation cannot consume the death method's -1 hit sentinel.
        hit_value = "0" if death and row[15] == "-1" else row[15]
        # Bit 1 skips TestUseMethod's precheck, not TaskLogic's movement
        # checks. Ground methods use column 10 for GetMaxPoint instead.
        can_position = bool(parse_int(group[5] or "0") & 2)
        # The client also plays the method's action when no event is listed.
        # Do not turn an empty placeholder, an unhandled effect, a cost or
        # a conditional method into a successful cosmetic skill.
        if (method.frames <= 0 or method.target_mode not in (1, 4, 7)
                or (not method.events and row[4] in ("", "0"))
                or (not can_position and row[9] not in ("", "0"))
                or any(not 30000 <= parse_int(e[2]) < 40000 for e in method.events)
                or any(v not in ("", "0") for v in (*group[8:14], *group[15:20], *group[24:],
                                                       row[5], *row[13:15], hit_value, *row[16:]))):
            raise ValueError(f"unsupported animation method: {method.key}")
        distance = parse_int(row[10] or "0")
        minimum = parse_int(row[9] or "0") if method.target_mode == 1 else 0
        if distance < 0 or minimum < 0 or (distance and minimum >= distance):
            raise ValueError(f"invalid animation range: {method.key}")
        return cls(definition.key, method.target_mode, method.frames, parse_int(row[8] or "0"),
                   as_f32(distance * metres_per_yard), minimum=as_f32(minimum * metres_per_yard),
                   can_position=can_position and method.target_mode == 1)


StrikeAction = NpcAnimation | ContactAction | ProjectileAction | AreaAction | SkillSequence | BranchAction


@dataclass(frozen=True)
class AttributeSearch:
    """Negative table 605 search types read raw player attributes, before bonuses."""
    index: int
    minimum: int
    maximum: int
    exclude: int
    first: bool

    def accepts(self, peer, at):
        if self.exclude and peer.timed_buffs.get(self.exclude, (0, 0))[1] > at:
            return False
        value = read_player_attributes(peer.saved_entry_blob).get(self.index, 0)
        return self.minimum <= value <= self.maximum


@dataclass(frozen=True)
class ThreatSearch:
    """Table 605. Every configured callback must compile independently."""
    skill: int
    flags: int
    reach: float
    frame: int
    players_only: bool
    through_walls: bool
    low: int
    high: int
    rank: int
    success: "StrikeAction | ThreatSearch | None"
    fallback: "StrikeAction | ThreatSearch | None"
    slot: int = 0
    attribute: AttributeSearch | None = None
    threat_percent: int = 0
    exclude: int = 0
    self_target: bool = False
    last_hated: bool = False
    local_search: bool = False
    first_hated: bool = False
    source_state: SelfState | None = None
    target_marker: tuple[int, int] | None = None
    scene_pick: int | None = None
    npc_alias: str = ""
    npc_grant: SelfState | None = None

    @staticmethod
    def _scene_order(target):
        return ThreatSearch._position_order(target.position, target.auto_id)

    @staticmethod
    def _position_order(position, auto_id):
        # QTree::SearchBox visits 32x32 blocks in X,Z order. Execute
        # pushes children 0..3 on a stack, visiting 3..0. The leaf set
        # is ordered by scene handle. Here AutoID represents that handle.
        x, _, z = position
        x, z = int(x), int(z)
        path = tuple(-(((z >> i) & 1) * 2 + ((x >> i) & 1)) for i in range(4, -1, -1))
        return x >> 5, z >> 5, path, auto_id

    def choose(self, origin, targets, hate, current, visible, draw, *, at=0):
        x, _, z = origin
        pool = []
        entries = targets.items()
        if self.scene_pick is not None:
            entries = sorted(entries, key=lambda pair: self._scene_order(pair[1]))
        for key, target in entries:
            if (self.first_hated or self.last_hated) and key not in hate:
                continue
            if self.players_only and target.pet is not None:
                continue
            if self.exclude:
                effects = target.pet.effects if target.pet else target.peer.timed_buffs
                if effects.get(self.exclude, (0, 0))[1] > at:
                    continue
            tx, _, tz = target.position
            if max(abs(int(tx) - int(x)), abs(int(tz) - int(z))) > self.high:
                continue
            if (tx - x)**2 + (tz - z)**2 < self.low**2:
                continue
            if not self.through_walls and not visible(target):
                continue
            if self.attribute:
                if not self.attribute.accepts(target.peer, at):
                    continue
                if self.attribute.first or self.scene_pick == 3:
                    return key, self.success, 1
                if self.scene_pick == 1:
                    pool[:] = [key]
                    continue
            if self.rank:
                # Search needs one eligible witness, then indexes the entire live hate list.
                ordered = sorted((k for k in hate if k in targets), key=hate.__getitem__, reverse=True)
                if ordered:
                    return ordered[min(self.rank, len(ordered)) - 1], self.success, 1
                break
            if self.first_hated or self.last_hated:
                pool.append(key)
                continue
            # The script increments the count before testing < 25. The last
            # array element retains AutoID zero, which schedules no callback.
            if len(pool) == 24:
                pool.append(None)
                break
            pool.append(key)
        if pool:
            if self.scene_pick == 1:
                return pool[0], self.success, 1
            if self.first_hated or self.last_hated:
                select = min if self.first_hated else max
                return select(pool, key=lambda k: self._scene_order(targets[k])), self.success, 1
            return pool[draw(len(pool))], self.success, 1
        return current, self.fallback, 25


@dataclass(frozen=True)
class HealStateChange:
    """A timed source event, independent of whether the heal actually changes HP."""
    frame: int
    exit_from: int | None
    grant: SelfState | None = None
    dispel: StateDispel | None = None
    search: ThreatSearch | None = None
    clear_cooldown: int = 0
    deferred: bool = False

    @classmethod
    def read(cls, manager, event, elapsed, duration):
        phase, delay = (parse_int(event[i] or "0") for i in (1, 3))
        if (phase not in (0, 4) or event[4] != "0" or not 0 <= delay <= duration or phase == 4 and delay
                or (event[2] != "20006" and event[7] not in ("", "0"))
                or any(v not in ("", "0") for v in event[9:])):
            raise ValueError(f"unsupported healing state event {event[0]}")
        start = elapsed if phase == 4 else None
        frame = elapsed + (duration if phase == 4 else delay)
        extra = event[8] if len(event) > 8 else ""
        if (event[2] == "20006" and event[5] in ("0", "2")
                and (extra in ("", "0") or phase == 4 and extra == "1")):
            limit = parse_int(event[7] or "0")
            return cls(frame, start, dispel=StateDispel.compile(manager, event, limit), deferred=extra == "1")
        # Unlike 20006 (atoi for the deferred flag), 20024 passes no
        # column 8 string to AddStateGroup. The client's socket is retained.
        if event[2] == "20024" or extra in ("", "0"):
            group = parse_int(event[5] or "0")
            seconds = parse_int(event[6] or "0")
            if event[2] == "20029" and group > 0 and seconds == 0:
                return cls(frame, start, clear_cooldown=group)
            if event[2] == "20024":
                if not seconds:
                    return cls(frame, start, grant=SelfState.read(manager, group))
                state = SelfState.shared_timer(manager, group)
                if seconds == state.seconds:
                    return cls(frame, start, grant=state)
        raise ValueError(f"unsupported healing state parameters {event[0]}")

    def apply(self, combat, npc, at, pending):
        if self.clear_cooldown:
            npc.skill_cooldowns.pop(self.clear_cooldown, None)
        elif self.deferred:
            # PushToDeleteList marks existing instances. A replacement
            # granted in this same exit must not be removed with them.
            retained = npc.effects.copy()
            self.dispel.apply(combat, retained)
            pending.update((g, npc.effects[g]) for g in npc.effects.keys() - retained.keys())
        elif self.dispel:
            self.dispel.apply(combat, npc.effects)
        elif not resists_effect(combat, npc.effects, self.grant.group, at):
            npc.add_self_state(combat, self.grant, at)


@dataclass(frozen=True)
class HealSlot:
    """BeHit applies the four slots after the direct component, in table order."""
    group: int
    restore: int = 0
    percent: bool = False
    state: SelfState | None = None
    stamina_percent: int = 0

    @classmethod
    def read(cls, manager, group):
        family = manager.table(205).row(group).cells
        if family[17] not in ("", "0"):
            if manager.table(149).row(parse_int(family[17])).cells[2] == "st_speedup":
                # The state script returns at CheckPlayer for ordinary NPCs.
                # The zero-interval child still pays its own stamina cost.
                key, = typed_value(family[3], 4)
                data = manager.table(204).row(key).cells
                duration, stamina = (parse_int(data[i] or "0") for i in (2, 16))
                values = typed_value(data[8], 4)
                if (duration <= 0 or stamina >= 0 or data[12] != "1" or data[3] != "1409"
                        or len(values) != 3 or tuple(values[:2]) != (1, 28) or values[2] <= 0
                        or any(v not in ("", "0", "*") for v in (*family[13:17], data[4],
                                                                  *data[9:12], *data[13:16], *data[17:]))):
                    raise ValueError(f"unsupported speed state {group}")
                return cls(group, state=SelfState(group, duration, 0, 0, attribute_child=key),
                           stamina_percent=stamina)
            return cls(group, state=SelfState.recovery_chain(manager, group))
        ids = typed_value(family[3], 4)
        if len(ids) == 1:
            data = manager.table(204).row(ids[0]).cells
            if data[2] == "-2":
                hp = parse_int(data[13] or "0")
                if (family[4] != "-1" or hp <= 0 or data[12] not in ("", "0", "1")
                        or any(v not in ("", "0", "*") for v in
                               (*family[13:18], *data[3:7], *data[8:12], *data[14:]))):
                    raise ValueError(f"unsupported healing slot {group}")
                return cls(group, restore=hp, percent=data[12] == "1")
        elif len(ids) > 1 and any(manager.table(204).row(k).cells[2] in ("", "0") for k in ids):
            if family[4] == "19" and any(manager.table(204).row(k).cells[3] not in ("", "0") for k in ids):
                return cls(group, state=SelfState.timed_traits(manager, group))
            return cls(group, state=SelfState.shared_timer(manager, group))
        return cls(group, state=SelfState.read(manager, group))

    def apply(self, combat, npc, at):
        if resists_effect(combat, npc.effects, self.group, at):
            return
        if self.restore:
            npc.restore_state_hp(combat, at, self.restore, self.percent)
        else:
            previous = npc.effects.get(self.group)
            npc.add_self_state(combat, self.state, at)
            if self.stamina_percent and npc.effects.get(self.group) is not previous:
                amount = int(as_f32(npc.max_stamina * self.stamina_percent / 100))
                npc.change_stamina(combat, amount, at)


@dataclass(frozen=True)
class SelfHeal:
    frame: int
    base: int
    percent: int
    critical: int
    double: bool
    slots: tuple[HealSlot, ...] = ()

    @staticmethod
    def locked_self(definition, method, event):
        # GetSkillTarget mode 4 locks the caster. Case 0 checks only that
        # lock, not nearby allies; overlapping actors pass IsDIR3.
        return (definition.group[23:24] == ('4',) and len(definition.methods) == 1
                and method.target_mask == 5 and method.row[7] == '1'
                and event[1:3] == ('1', '10001') and event[4:8] == ('0', '30', '0', '180')
                and not any(v not in ('', '0') for v in event[8:]))

    @classmethod
    def timeline(cls, manager, definition, definitions=None, scale=None):
        """Each method has its own hit budget. Exit events precede the next method's frame zero."""
        result = []
        elapsed = 0
        for method in definition.methods:
            row = method.row
            if (not method.target_mask & 1 or method.frames < 0 or row[7] not in ("", "0", "1")
                    or any(v not in ("", "0") for v in (*row[13:15], *row[16:19], *row[31:33],
                                                         *row[35:37], *row[38:48], *row[49:]))
                    or len(definition.methods) > 1 and row[37] not in ("", "0")):
                raise ValueError(f"unsupported self healing method {method.key}")
            base, percent = (parse_int(v or "0") for v in row[33:35])
            limit, repeats = (parse_int(v or "0") for v in row[11:13])
            critical = parse_int(row[48] or "0")
            double = bool(parse_int(row[8] or "0") & (1 << 17))
            slots = []
            for i in range(19, 31, 3):
                group = parse_int(row[i] or "0")
                if group <= 0:
                    continue  # BeHit skips empty groups before reading chance.
                if row[i + 1] != "100" or row[i + 2] not in ("", "0", "1"):
                    raise ValueError(f"unsupported healing state slot {method.key}/{i}")
                slots.append(HealSlot.read(manager, group))
            slots = tuple(slots)
            events = []
            for e in method.events:
                kind = parse_int(e[2])
                if 30000 <= kind < 40000:
                    continue
                phase, delay = (parse_int(e[i] or "0") for i in (1, 3))
                if kind == 20013 and phase == 0 and 0 <= delay <= method.frames:
                    continue  # AddTalismanSkill has no ordinary NPC receiver.
                if (kind == 20012 and definitions is not None and method is definition.methods[-1]
                        and phase in (0, 4) and e[4] == "80" and e[6] in ("", "0", "1")
                        and not any(int(v or 0) for v in e[7:]) and not delay):
                    # G_MethodTrigger passes data1 to Skill_Trigger. The subsequent
                    # argument comes from GetMethodData, not the event's data2.
                    frame = elapsed + (method.frames if phase == 4 else 0)
                    search = _compile_search(definitions, definition, method, e, frame, scale)
                    if phase == 0 and (search.success or search.fallback):
                        raise ValueError(f"early skill handoff {e[0]}")
                    events.append((phase, HealStateChange(frame, elapsed if phase == 4 else None, search=search)))
                    continue
                if kind in (20006, 20024, 20029):
                    events.append((phase, HealStateChange.read(manager, e, elapsed, method.frames)))
                    continue
                if (kind != 10001 or (e[4] != "3" and not cls.locked_self(definition, method, e))
                        or row[7] != "1" or min(limit, repeats) <= 0 or base < 0
                        or (percent <= 0 and (base or percent or not slots))
                        or any(v not in ("", "0") for v in e[8:])):
                    raise ValueError(f"unsupported self healing event {e[0]}")
                for frame in trigger_frames(phase, delay, method.frames):
                    events.append((phase, cls(elapsed + frame, base, percent, critical, double, slots)))
            hits = 0
            for _, event in sorted(events, key=lambda pair: (pair[1].frame, pair[0])):
                if isinstance(event, cls):
                    if hits >= repeats:
                        continue
                    hits += 1
                result.append(event)
            if not hits and (base or percent or slots):
                raise ValueError(f"missing self healing probe {method.key}")
            elapsed += method.frames
        if not any(isinstance(event, cls) for event in result):
            raise ValueError(f"empty healing action {definition.key}")
        if any(isinstance(step, HealStateChange) and step.search for step in result[:-1]):
            raise ValueError(f"nonterminal search in self heal {definition.key}")
        return tuple(result)

    def amount(self, combat, npc, active, roll, at):
        # GetCalData(7) uses ordinary NPC scaling 100 and no resistance.
        sentry = npc.sentry
        power = max(0, sentry.spell + modifier(combat, active, 0, 22))
        luck = min(120, 100 + roll + modifier(combat, active, 0, 13))
        value = combat.spell_noncritical(power, 100, self.base, luck, self.percent, 0,
                                         sentry.level, combat.levels[sentry.level].spell_factor)
        output = as_f32(1 + modifier(combat, active, 1, 38) / 10000)
        overall = as_f32(1 + max(-9900, modifier(combat, active, 1, 67)) / 10000)
        value = int(as_f32(as_f32(value) * output) * overall)
        value = sentry.scale_heal(combat.manager, npc.fight_experience, value)
        value = CriticalRoll().resolve(combat, value, 18, sentry.spell_critical_chance, active,
                                       (self.critical, 0, 0), healing=True)
        # Direct healing walks every trait 14 entry, including initial
        # states without attribute modifiers or a CombatEffect registration.
        value += sum(trait_values(combat, active, at, 16))
        return max(0, value) * (2 if self.double else 1)


@dataclass(frozen=True)
class SelfAction:
    skill: int
    frame: int
    frames: int
    states: tuple[SelfState, ...]
    cooldown_group: int
    cooldown: int
    reach: float = 0
    slot: int = 0
    aimed: bool = False
    healing_steps: tuple[SelfHeal | HealStateChange, ...] = ()
    cost_method: SkillMethod | None = None

    @classmethod
    def state_timeline(cls, manager, definition):
        """Source-only grants and removals with no BeHit probe."""
        group = definition.group
        if (group[6] != "1" or group[23] != "4" or group[5] not in ("", "0", "1", "2", "3")
                or any(v not in ("", "0") for v in (*group[8:11], *group[15:20], group[22], *group[24:]))):
            raise ValueError(f"unsupported state timeline {definition.key}")
        steps = []
        elapsed = 0
        for method in definition.methods:
            row = method.row
            if (method.frames <= 0 or method.target_mask != 1 or row[7] not in ("", "0", "1")
                    or any(v not in ("", "0") for v in (row[5], row[9], row[10], *row[13:]))):
                raise ValueError(f"unsupported state method {method.key}")
            events = []
            for event in method.events:
                if 30000 <= int(event[2]) < 40000:
                    continue
                if event[2] not in ("20006", "20024"):
                    raise ValueError(f"unsupported state event {event[0]}")
                step = HealStateChange.read(manager, event, elapsed, method.frames)
                events.append(step)
            # Fixed events, then Vanish, then the next method at age zero.
            steps.extend(sorted(events, key=lambda step: (step.frame, step.exit_from is not None)))
            elapsed += method.frames
        if not steps:
            raise ValueError(f"empty state timeline {definition.key}")
        return tuple(steps)

    @classmethod
    def barrier(cls, manager, definition):
        method, = definition.methods
        event, = (e for e in method.events if not 30000 <= int(e[2]) < 40000)
        offset = parse_int(event[3] or "0")
        if (method.target_mask != 1 or event[2] != "20024" or not 0 <= offset <= method.frames
                or method.row[8] != "32" or any(v not in ("", "0") for v in
                    (event[1], event[4], *event[6:], method.row[7], method.row[10], *method.row[13:]))):
            raise ValueError(f"unsupported targeted self shield: {method.key}")
        group = parse_int(event[5])
        seconds, shield = TimedShield.read(manager, group)
        state = SelfState(group, seconds, 0, 0, shield=shield)
        cd, duration = (parse_int(v or "0") for v in definition.group[20:22])
        if cd <= 0 or duration <= 0:
            raise ValueError(f"unsupported shield cooldown: {method.key}")
        return cls(definition.key, offset, method.frames, (state,), cd, duration, aimed=True)

    @classmethod
    def read(cls, manager, definition, definitions=None, scale=None):
        cd, seconds = (parse_int(v or "0") for v in definition.group[20:22])
        if cd < 0 or seconds < 0 or (cd and not seconds):
            raise ValueError(f"unsupported self cooldown {definition.key}")
        # ProcessFirstSkillMethod checks column 20 before looking up
        # the duration. Without a group there is no timer to start.
        if not cd:
            seconds = 0
        if any(m.row[7] == "1" and (any(v not in ("", "0") for v in m.row[33:35])
                                 or any(v not in ("", "0") for v in m.row[19:31:3]) and m.triggers(10001))
               for m in definition.methods):
            steps = SelfHeal.timeline(manager, definition, definitions, scale)
            source = definition.methods[0] if definition.methods[0].row[37] not in ("", "0") else None
            if source:
                source.stamina_cost(100)
            return cls(definition.key, steps[0].frame, sum(m.frames for m in definition.methods),
                       (), cd, seconds, healing_steps=steps, cost_method=source)
        if any(m.triggers(20006) for m in definition.methods) or (
                sum(len(m.triggers(20024)) for m in definition.methods) > 1
                and not any(m.triggers(10001) for m in definition.methods)):
            steps = cls.state_timeline(manager, definition)
            return cls(definition.key, steps[0].frame, sum(m.frames for m in definition.methods),
                       (), cd, seconds, healing_steps=steps)
        elapsed = 0
        frame = None
        states = []
        for method in definition.methods:
            row = method.row
            events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
            # Damage coefficients on an empty recovery animation cannot
            # cause a hit. Keep the frames and still reject hidden payloads.
            tail = row[31:] if events else (*row[31:35:2], *row[35:])
            if (not method.target_mask & 1 or method.frames < 0 or row[7] not in ("", "0", "1")
                    or any(v not in ("", "0") for v in (*row[13:19], *tail))):
                raise ValueError(f"unsupported self method {method.key}")
            if not events:
                if any(v not in ("", "0") for v in row[19:31]):
                    raise ValueError(f"unresolved self-state phase {method.key}")
                elapsed += method.frames
                continue
            if len(events) != 1 or frame is not None:
                raise ValueError(f"mixed self triggers {method.key}")
            event, = events
            offset = parse_int(event[3] or "0")
            if event[2] == "20024":
                # GetSrcCha: no hit probe or per-hit state slots. A nonzero
                # duration is supplied by the trigger instead of the group.
                duration = parse_int(event[6] or "0")
                if (method.target_mask != 1 or event[1] != "0" or event[4] != "0"
                        or not 0 <= offset <= method.frames or duration < 0
                        or any(v not in ("", "0") for v in (*event[7:], *row[19:31]))):
                    raise ValueError(f"unsupported scheduled self trigger {method.key}")
                state = SelfState.read(manager, parse_int(event[5]))
                if duration and (state.interval or duration > state.seconds):
                    raise ValueError(f"unsupported self duration {method.key}")
                states.append(replace(state, seconds=duration) if duration else state)
                frame = elapsed + offset
                elapsed += method.frames
                continue
            if (event[2] != "10001" or event[4] != "3" or event[1] not in ("", "0", "4")
                    or not 0 <= offset <= method.frames or event[7] not in ("", "0", "180")
                    or any(v not in ("", "0") for v in (*event[5:7], *event[8:]))):
                raise ValueError(f"unsupported self trigger {method.key}")
            frame = elapsed + (method.frames if event[1] == "4" else offset)
            for i in range(19, 31, 3):
                group, chance, source = (parse_int(v or "0") for v in row[i:i+3])
                if not (group or chance or source):
                    continue
                if group <= 0 or chance != 100 or source not in (0, 1):
                    raise ValueError(f"unsupported self-state slot {method.key}/{i}")
                states.append(SelfState.read(manager, group))
            elapsed += method.frames
        if frame is None or not states:
            raise ValueError(f"unsupported self skill {definition.key}")
        return cls(definition.key, frame, elapsed, tuple(states), cd, seconds)


@dataclass(frozen=True)
class SkillLink:
    """A new skill task requested by an exit event, independent of the AI combo queue."""
    source: ProjectileAction | AreaAction | ContactAction | SelfAction
    successor: "StrikeAction | SelfAction | SkillLink"
    within: float | None

    @property
    def skill(self):
        return self.source.skill

    @property
    def reach(self):
        return self.source.reach


AttackAction = StrikeAction | ThreatSearch | SelfAction | SkillLink


@dataclass(frozen=True, slots=True)
class NpcCastRange:
    """TaskLogic positioning before a cast, independent of the impact radius."""
    minimum: float
    maximum: float
    can_position: bool

    def side(self, distance, caster_size, target_size):
        # GetAttackDistance subtracts the caster first at float precision.
        gap = as_f32(as_f32(as_f32(distance) - as_f32(caster_size)) - as_f32(target_size))
        if self.minimum and gap < self.minimum:
            return -1
        if self.maximum and gap >= self.maximum:
            return 1
        return 0

    @classmethod
    def read(cls, action, scale):
        if isinstance(action, SkillLink):
            action = action.source
        if isinstance(action, NpcAnimation):
            return cls(action.minimum, action.reach, action.can_position)
        if isinstance(action, SkillSequence):
            method = action.entry_method
        elif isinstance(action, BranchAction):
            method = action.steps[0].method if action.steps else None
        else:
            method = getattr(action, "method", None)
        if method and method.target_mode == 1:
            minimum = parse_int(method.row[9] or "0")
            return cls(as_f32(minimum * scale), action.reach, method.npc_positioning)
        return cls(0, action.reach, True)


def _attack_family(definitions, skill):
    families = [t for t in (196, 214, 217, 220, 1362, 1365)
                if skill in definitions.manager.table(t).by_key]
    if len(families) != 1:
        raise ValueError(f"expected one NPC family for skill {skill}, found {families}")
    return families[0]


@dataclass(frozen=True)
class NpcCastStates:
    target_mode: int
    target_required: tuple[frozenset[int], ...]
    required: tuple[frozenset[int], ...]
    forbidden: frozenset[int]

    @classmethod
    def read(cls, definitions, skill):
        group = definitions[_attack_family(definitions, skill), skill].group

        def requirements(text):
            # Each array entry must pass. A table 208 binding succeeds
            # when any one of its member states is present.
            refs = typed_value(text, 4) if text else ()
            return tuple(cast_state_groups(definitions.manager, str(k)) for k in refs if k > 0)

        return cls(parse_int(group[23] or "0"), requirements(group[11]), requirements(group[12]),
                   cast_state_groups(definitions.manager, group[13]))

    def allows(self, npc, now, target):
        def present(key):
            return (npc.effects.get(key, (0, 0))[1] > now
                    or any(c.state.group == key and c.until > now for c in npc.cycles.values()))

        if any(present(key) for key in self.forbidden) or any(
                not any(present(key) for key in choices) for choices in self.required):
            return False
        if not self.target_required:
            return True
        if self.target_mode == 4:
            return all(any(present(key) for key in choices) for choices in self.target_required)
        if self.target_mode != 1:
            return True  # No target AutoID supplied to TestUseSkill.
        if target is None:
            return False
        active = target()[2]
        return all(any(active.get(key, (0, 0))[1] > now for key in choices)
                   for choices in self.target_required)


@dataclass(frozen=True)
class NpcSummon:
    category: int
    template: int
    limit: int
    lifetime: int
    sentry: "Sentry"
    share_hate: bool = True
    replace_oldest: bool = False
    death_counter: StateCounter | None = None
    radius: float = 0
    max_distance: float = 0
    requires_combat: bool = False
    alias: str = ""
    follow_steps: int = 0
    title_format: str = ""
    portal: str = ""

    @classmethod
    def from_script(cls, definitions, method, scale):
        manager = definitions.manager
        row = _summon_script_row(manager.table(377), method.key)
        portal, alias = row[2], row[4]
        template, category = parse_int(row[3]), parse_int(row[5])
        profile = manager.table(306).row(category).cells
        radius = parse_float(profile[2] or "0")
        limit = parse_int(profile[12] or "0")
        if (not portal or min(template, category, limit) <= 0 or not radius >= 0
                or profile[4] != "1" or profile[8] != "1" or profile[13] != "-1"
                or any(v not in ("", "0") for v in (profile[3], *profile[5:8], *profile[9:12], *profile[14:]))):
            raise ValueError(f"unsupported portal summon profile {category}")
        npc = manager.table(82).row(template).cells
        fight = manager.table(88).row(parse_int(npc[4])).cells
        selection = manager.table(500).row(parse_int(npc[5])).cells
        # Resolve the summoned NPC's normal default action. Reject recursive
        # scripts before entering Sentry.read, including through a jump.
        if (parse_int(fight[24]) <= 0 or selection[2:5] != ("14", "", "")
                or any(v not in ("", "0") for v in (*npc[15:20], *selection[6:]))):
            raise ValueError(f"unsupported portal summon template {template}")
        weight, skill = typed_value(selection[5], 4)
        if weight != 100 or skill <= 0:
            raise ValueError(f"unsupported portal summon selection {selection[1]}")
        child = definitions[_attack_family(definitions, skill), skill]
        local = {0, *(m.key for m in child.methods)}
        if (any(m.triggers(t) for m in child.methods for t in (20012, 20014, 20015))
                or any(parse_int(e[7] or "0") not in local for m in child.methods for e in m.triggers(10006))):
            raise ValueError(f"nested portal summon skill {skill}")
        for group in typed_value(npc[13], 4) if npc[13] else ():
            if group > 0:
                SelfState.initial(manager, group)
        sentry = Sentry.read(definitions, npc, fight, scale)
        # Summon_AddOne only registers SetNaturalLife for positive seconds.
        return cls(category, template, limit, 0, sentry, radius=radius, requires_combat=True,
                   alias=alias, portal=portal)

    @classmethod
    def read(cls, definitions, event, metres_per_yard, *, at_source=False):
        category, template, override = (parse_int(v or "0") for v in event[4:7])
        manager = definitions.manager
        profile = manager.table(306).row(category).cells
        limit = override or parse_int(profile[12] or "0")
        seconds = parse_int(profile[7] or "0")
        share = profile[4] == "1"
        counter = StateCounter.read(manager, parse_int(profile[10])) if profile[10] not in ("", "0") else None
        radius, distance = (parse_float(v or "0") for v in profile[2:4])
        follow = parse_int(profile[5] or "0")
        # Follow distance, owner title and portrait are independent flags.
        # cha_list[24] is the faction, not the summon_type key.
        companion = at_source and follow > 0
        if (event[1] != "0" or min(category, template, limit, seconds) <= 0
                or not (radius >= 0 and distance >= 0) or profile[8] not in ("", "0", "1")
                or not at_source and (radius or distance or profile[8] == "1" or event[8])
                or at_source and (not share or counter is not None)
                or profile[4] not in ("", "0", "1") or profile[13] not in ("-1", "0")
                or (not share and (counter is None or counter.initial))
                or any(profile[i] not in ("", "0", "1") for i in (11, 15))
                or not companion and (follow or profile[11] == "1" or profile[15] == "1")
                or any(v not in ("", "0", "0.0") for v in
                       (event[7], *event[9:], profile[6], profile[9], profile[14], *profile[16:]))):
            raise ValueError(f"unsupported summon profile {category}")
        npc = manager.table(82).row(template).cells
        fight = manager.table(88).row(parse_int(npc[4])).cells
        if parse_int(fight[24]) <= 0 or not companion and any(v not in ("", "0") for v in npc[15:20]):
            raise ValueError(f"unsupported summon template {template}")
        # Validate spawn effects before accepting a summon branch. A later
        # spawn must not discover an unsupported state after the cast started.
        for group in typed_value(npc[13], 4) if npc[13] else ():
            if group > 0:
                SelfState.initial(manager, group)
        title = ""
        if profile[11] == "1":
            pattern = manager.table(27).row(169).cells[1]
            if pattern.count("%s") != 2 or "%" in pattern.replace("%s", ""):
                raise ValueError("unsupported summon title format")
            title = pattern % ("%s", profile[0])
        sentry = Sentry.read(definitions, npc, fight, metres_per_yard, summoned=True, companion=companion)
        if not companion and share == sentry.choices[0].action.local_search:
            raise ValueError(f"summon requires independent target search {category}")
        return cls(category, template, limit, seconds, sentry, share, profile[13] == "0", counter,
                   radius, distance, profile[8] == "1", event[8], follow, title)


def _summon_probe(definitions, definition, slot, launch, metres_per_yard):
    """Resolve both unit banks before a collision can enqueue a delayed summon."""
    manager = definitions.manager

    method = definition.methods[slot]

    def read_unit(event):
        unit, bank = method_unit(manager, parse_int(event[4]))
        if (unit[3] != "0" or event[5:7] != ("0", "1") or any(v not in ("", "0") for v in event[8:])):
            raise ValueError(f"unsupported summon launch {event[0]}")
        return unit, tuple(manager.table(bank).row(k).cells for k in typed_value(unit[2], 4))

    unit, (probe, redirect, follow) = read_unit(launch)
    if (probe[1:5] != ("0", "10001", "0", "1") or probe[6:8] != ("0", "180")
            or redirect[1:5] != ("2", "10011", "0", "2")
            or any(v not in ("", "0") for v in (*probe[8:], *redirect[5:]))
            or follow[1] != "2" or follow[3] != "0" or parse_int(probe[5]) <= 0):
        raise ValueError(f"unsupported collision probe {unit[1]}")
    if 30000 <= parse_int(follow[2]) < 40000 and unit[20] == "1" and launch[7] == "6":
        # Client-only reaction on a visual unit without a server impact.
        if any(v not in ("", "0") for v in (*method.row[13:14], *method.row[15:])):
            raise ValueError(f"unexpected visual contact {method.key}")
        return AreaEvent(launch, unit=unit)
    if (follow[2] != "10002" or follow[7] != "2" or launch[7] not in ("", "0")
            or method.row[20:22] != ("100", "1")
            or any(v not in ("", "0") for v in (*method.row[13:19], *method.row[22:]))):
        raise ValueError(f"unsupported summon collision {method.key}")
    child, (summon,) = read_unit(follow)
    delay = parse_int(summon[3])
    if summon[2] != "20014" or not 0 <= delay <= parse_int(child[4]):
        raise ValueError(f"unsupported collision child {child[1]}")
    spec = NpcSummon.read(definitions, summon, metres_per_yard)
    gain = StateCounter.read(manager, parse_int(method.row[19]))
    if not gain.initial or not spec.death_counter or not gain.members <= spec.death_counter.members:
        raise ValueError("incompatible summon counter transitions")
    tick = LOGIC_STEP_MS / 1000
    timing = SkillTiming(parse_int(child[4]) * tick, (delay * tick,))
    release = AreaAction(definition.key, slot, method, timing, (AreaEvent(summon, summon=spec),),
                         0, 1, 0, 1)
    return AreaEvent(probe, parse_int(probe[5]) * metres_per_yard, 180, counter=gain, on_contact=release)


def _caster_state(manager, event):
    group = parse_int(event[5])
    family = manager.table(205).row(group).cells
    if family[4] != "-1":
        return AreaEvent(event, self_state=SelfState.read(manager, group))
    child, = typed_value(family[3], 4)
    data = manager.table(204).row(child).cells
    percent = parse_int(data[13])
    if (data[2] != "-2" or data[12] != "1" or not 0 < percent <= 100
            or any(v not in ("", "0") for v in
                   (*family[13:18], *data[3:7], *data[8:12], *data[14:]))):
        raise ValueError(f"unsupported instant recovery {group}")
    return AreaEvent(event, heal_percent=percent)


def _ground_summon_variants(definitions, definition, scale):
    """A zero-range ground selector and mutually exclusive 20014 casts."""
    first, *variants = definition.methods
    if not variants or first.row[10] not in ("", "0"):
        raise ValueError(f"expected source point for {definition.key}")
    tick = LOGIC_STEP_MS / 1000
    events = first.triggers(10006)
    frame = definitions._decision_frame(first, events)
    if (not frame or any(e[4] != "6" or not 0 < parse_int(e[5]) < 100 for e in events)
            or any(v not in ("", "0") for v in first.row[13:])):
        raise ValueError(f"unsupported summon selector {first.key}")
    manager = definitions.manager
    jumps = tuple(MethodJump.read(manager, definition, 0, e, decision_frame=frame) for e in events)
    if {j.destination for j in jumps} != set(range(2, len(definition.methods))):
        raise ValueError(f"incomplete summon selector {first.key}")
    steps = [BranchStep(first, None, (), jumps, frame)]
    for slot, method in enumerate(variants, 1):
        launch, end = (e for e in method.events if not 30000 <= parse_int(e[2]) < 40000)
        if (launch[1:3] != ("0", "20014") or end[1:3] != ("4", "10006")
                or any(v not in ("", "0") for v in (*method.row[13:], *end[3:]))
                or method.frames <= 0 or method.row[11:13] != ("1", "1")):
            raise ValueError(f"unsupported summon variant {method.key}")
        spec = NpcSummon.read(definitions, launch, scale, at_source=True)
        at, = trigger_frames(0, parse_int(launch[3] or "0"), method.frames)
        area = AreaAction(definition.key, slot, method, SkillTiming(method.frames * tick, (at * tick,)),
                          (AreaEvent(launch, summon=spec),), 0, 0, parse_int(method.row[8] or "0"), 0,
                          self_target=True)
        stop = MethodJump.read(manager, definition, slot, end)
        steps.append(BranchStep(method, area, (), (stop,)))
    return BranchAction(definition.key, 0, tuple(steps), self_target=True, ground_target=True)


def _summon_branch(definitions, definition, metres_per_yard):
    """Compile a self-cast chain with source counters and natural-end branches."""
    manager = definitions.manager
    steps = []
    tick = LOGIC_STEP_MS / 1000
    if definition.group[23] != "4":
        raise ValueError("expected self-directed summon chain")
    categories = set()
    for slot, method in enumerate(definition.methods):
        jumps, events = [], []
        limit, repeats = map(parse_int, method.row[11:13])
        if min(method.frames, limit, repeats) <= 0:
            raise ValueError(f"invalid summon stage {method.key}")
        for event in method.events:
            phase, kind, frame = (parse_int(v or "0") for v in event[1:4])
            if 30000 <= kind < 40000:
                continue
            if kind == 10006 and phase in (3, 4):
                jumps.append(MethodJump.read(manager, definition, slot, event, natural=True))
                continue
            if phase == 4:
                frame = method.frames
            if not 0 <= frame <= method.frames or phase not in (0, 4):
                raise ValueError(f"unsupported summon timeline {event[0]}")
            if kind == 10002 and not phase:
                action = _summon_probe(definitions, definition, slot, event, metres_per_yard)
                if action.counter:
                    categories.add(action.on_contact.events[0].summon.category)
            elif (kind == 20024 and not phase and event[4] == "0"
                  and all(v in ("", "0") for v in event[6:])):
                action = _caster_state(manager, event)
            elif (kind == 10001 and not phase and event[4] == "1" and parse_int(event[5]) > 0
                  and event[6:8] == ("0", "180") and all(v in ("", "0") for v in event[8:])):
                action = AreaEvent(event, parse_int(event[5]) * metres_per_yard, 180)
            elif (kind == 20006 and event[4:6] == ("0", "1")
                  and all(v in ("", "0") for v in event[7:])):
                action = AreaEvent(event, dispel=StateDispel.compile(manager, event, 0))
            elif kind == 20015 and all(v in ("", "0") for v in event[7:]):
                category, count, reason = (parse_int(v or "0") for v in event[4:7])
                if category not in categories or count < 0 or reason not in (1, 2):
                    raise ValueError(f"unsupported summon dismissal {event[0]}")
                action = AreaEvent(event, dismiss=(category, count, reason))
            else:
                raise ValueError(f"unsupported summon branch trigger {event[0]}")
            events.append((frame, phase, action))
        if not events:
            raise ValueError(f"empty summon stage {method.key}")
        events.sort(key=lambda item: item[:2])
        timing = SkillTiming(method.frames * tick, tuple(frame * tick for frame, _, _ in events))
        area = AreaAction(definition.key, slot, method, timing, tuple(e for _, _, e in events),
                          0, limit, parse_int(method.row[8]), repeats, nearby=True)
        steps.append(BranchStep(method, area, (), tuple(jumps)))
    return BranchAction(definition.key, 0, tuple(steps), self_target=True)


def _summon_fields(definitions, definition, metres_per_yard, *, summoned):
    """Resolve the complete summon graph before admitting the parent into a combo."""
    method, = definition.methods
    events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
    scripted = {}
    if definition.group[23] != "1" or method.frames <= 0:
        raise ValueError(f"unsupported summon targeting {method.key}")
    if summoned:
        # 10011 mode 0 copies the source into the method destination.
        # Only fold it with 20001 when nothing in between can retarget.
        redirect, death = events[-2:]
        if (redirect[2] != "10011" or death[1:3] != ("4", "20001")
                or not (redirect[1:4] == ("4", "10011", "0")
                        or redirect[1] == "0" and parse_int(redirect[3]) == method.frames)
                or any(v not in ("", "0") for v in (*redirect[4:], *death[3:]))):
            raise ValueError(f"expected terminal summon removal {method.key}")
        scripted[redirect] = None
        scripted[death] = AreaEvent(death, death_reason=0)
        events = events[:-2]
    specs = {}
    markers = 0
    for event in events:
        if (event[1:3] == ("0", "20024") and event[4] == "1"
                and all(v in ("", "0") for v in event[6:])):
            group = parse_int(event[5])
            seconds, successor = FightTransition._marker(definitions.manager, group)
            if seconds <= 0 or successor:
                raise ValueError(f"unsupported summon target marker {group}")
            scripted[event] = AreaEvent(event, target_marker=(group, seconds))
            markers += 1
        elif event[2] == "20014" and not summoned:
            key = event[4:]
            if key not in specs:
                specs[key] = NpcSummon.read(definitions, event, metres_per_yard)
            if not specs[key].share_hate:
                raise ValueError("independent summon needs a collision origin")
            scripted[event] = AreaEvent(event, summon=specs[key])
        elif event[2] != "10002":
            raise ValueError(f"unsupported summon trigger {event[0]}")
    if (not summoned and not specs or markers != int(bool(events))
            or bool(events) != bool(method.triggers(10002))):
        raise ValueError(f"incomplete summon method {method.key}")
    if not events and any(v not in ("", "0") for v in method.row[13:]):
        raise ValueError(f"unexpected retirement effects {method.key}")
    return definitions.fields(definition.table, definition.key, metres_per_yard,
                              npc_control=True, scripted=scripted)


@dataclass(frozen=True)
class SceneSpawn:
    """A script-created scene NPC, with no summon owner or expiry link."""
    area: int
    template: int
    alias: str
    radius: float
    aggro_area: int
    initial_hate: int
    sentry: "Sentry"


# Skill_Trigger in fb_biluoxianfu/m_biluo_furen.c and Npc_Init in
# n_bl_chuti.c. The script name is resolved from table 149, not the skill ID.
SCENE_SPAWNS = {"m_biluo_furen": (3199, 34127, "bl_chuti", 3.0, 3206, 10)}


def _summon_script_row(table, key):
    """CheckLine(377, iMethodID) uses the server's integer index."""
    if key not in table.ambiguous:
        return table.row(key).cells
    if table.registration.key_column != 1 or table.invalid_keys:
        raise ValueError("invalid summon script index")
    rows = sorted(table.records, key=lambda r: parse_int(r.cells[1]))
    if parse_int(rows[0].cells[1]) < 0 or parse_int(rows[-1].cells[1]) <= 65529 or len(rows) * 8 > 1024:
        raise ValueError("unverified duplicate summon script index")
    # The bundled 32-bit libc merge takes equal elements from the left.
    # CExcelIndex::Find returns the first equal midpoint it inspects.
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi) // 2
        cells = rows[mid].cells
        value = parse_int(cells[1])
        if value == key:
            return cells
        if value < key:
            lo = mid + 1
        else:
            hi = mid
    raise ValueError(f"missing summon method {key}")


def _portal_summons(definitions, definition, method, scale):
    events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
    frames = tuple(parse_int(e[3] or "0") for e in events)
    if (method.frames <= 0 or method.row[11:13] != ("1", "1")
            or any(v not in ("", "0") for v in method.row[13:])
            or not all(0 <= f <= method.frames for f in frames) or tuple(sorted(frames)) != frames):
        raise ValueError(f"unsupported portal summon method {method.key}")
    for event in events:
        if event[1:3] != ("0", "20012") or any(v not in ("", "0") for v in event[7:]):
            raise ValueError(f"mixed portal summon events {method.key}")
        script = definitions.manager.table(149).row(parse_int(event[4])).cells
        if script[2] != "m_skillsummon" or script[26] != "1":
            raise ValueError(f"unsupported portal summon script {event[4]}")
    # iData is not a point ordinal. Each trigger runs the same lookup.
    spec = NpcSummon.from_script(definitions, method, scale)
    tick = LOGIC_STEP_MS / 1000
    return AreaAction(definition.key, 0, method, SkillTiming(method.frames * tick, tuple(f * tick for f in frames)),
                      tuple(AreaEvent(e, summon=spec) for e in events), parse_int(method.row[10] or "0") * scale,
                      0, parse_int(method.row[8]), 0, self_target=True)


def _scene_spawn_sequence(definitions, definition, scale):
    first, method, last = definition.methods
    server = [(m, e) for m in definition.methods for e in m.events if not 30000 <= int(e[2]) < 40000]
    if (len(server) != 1 or server[0][0] is not method or server[0][1][1:3] != ("0", "20012")
            or any(m.frames <= 0 for m in definition.methods)
            or any(v not in ("", "0") for m in (first, last) for v in m.row[13:])):
        raise ValueError(f"unsupported scene spawn sequence {definition.key}")
    trigger = server[0][1]
    frame = parse_int(trigger[3])
    manager = definitions.manager
    script = manager.table(149).row(parse_int(trigger[4])).cells
    if (not 0 <= frame <= method.frames or script[2] not in SCENE_SPAWNS or script[26] != "1"
            or trigger[5:8] != ("1", "1", "2") or any(v not in ("", "0") for v in trigger[8:])):
        raise ValueError(f"unsupported scene spawn script {trigger[0]}")
    area, template, alias, radius, aggro_area, hate = SCENE_SPAWNS[script[2]]
    row = manager.table(82).row(template).cells
    selection = manager.table(500).row(parse_int(row[5])).cells
    if "5" in selection[2:42:4]:
        raise ValueError(f"nested scene opening {template}")
    profile = Sentry.read(definitions, row, manager.table(88).row(parse_int(row[4])).cells, scale, boss=True)
    # The independent NPC keeps its own RuleOption errors and exact
    # intervals. Its future attacks are not events of the spawning method.
    spec = SceneSpawn(area, template, alias, radius, aggro_area, hate, profile)
    tick = LOGIC_STEP_MS / 1000
    # Without a Hit or CreateUnit event the method's copied damage,
    # state and unit columns never execute.
    stage = AreaAction(definition.key, 1, method, SkillTiming(method.frames * tick, (frame * tick,)),
                       (AreaEvent(trigger, scene_spawn=spec),), parse_int(method.row[10]) * scale,
                       1, parse_int(method.row[8]), 1)
    return SkillSequence(definition.key, parse_int(first.row[10] or "0") * scale,
                         first.frames + method.frames + last.frames, parse_int(first.row[8]),
                         ((first.frames, stage),), entry_method=first)


def _threat_search(definitions, definition, metres_per_yard, *, summoned=False, seen=frozenset()):
    if len(definition.methods) != 1:
        raise ValueError(f"script in a multi-method skill {definition.table}/{definition.key}")
    method, = definition.methods
    events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
    if (len(events) == 2 and events[0][1:3] == ("0", "10001")
            and all(v in ("", "0") for v in (*events[0][3:], *method.row[13:]))):
        # An empty, zero-radius probe has no damage, states, reaction or
        # collision triggers and cannot change the following script target.
        events = events[1:]
    if len(events) != 1:
        raise ValueError(f"script with other events in method {method.key}")
    event, = events
    if (event[2] != "20012" or event[1] not in ("0", "4") or event[4] != "80"
            or any(int(v or 0) for v in event[6:])):
        raise ValueError(f"unsupported script trigger {method.key}")
    flags = parse_int(method.row[8] or "0")
    frame = method.frames if event[1] == "4" else parse_int(event[3] or "0")
    if not 0 <= frame <= method.frames or (frame + 1 < method.frames and not flags & (1 << 16)):
        raise ValueError(f"unsupported script handoff {method.key}")
    return _compile_search(definitions, definition, method, event, frame, metres_per_yard, summoned=summoned, seen=seen)


def _scripted_area(definitions, definition, scale, seen):
    """Fixed source changes, a locked check and/or a field before a terminal search."""
    method, = definition.methods
    if (definition.key in seen or definition.group[23] != "1" or method.frames <= 0
            or method.row[8] not in ("32", "34") or any(v not in ("", "0") for v in
                (*method.row[13:31], *method.row[35:]))):
        raise ValueError(f"unsupported script method: {method.key}")
    events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
    fields = method.triggers(10002)
    scripts = method.triggers(20012)
    contacts = method.triggers(10001)
    if (len(contacts) > 1 or len(fields) > 1 or len(scripts) > 1 or bool(scripts) != bool(fields)
            or not (contacts or scripts) or not contacts and any(method.damage_terms())
            or any(e[1] != "0" or not 0 <= parse_int(e[3]) <= method.frames for e in events)):
        raise ValueError(f"unsupported script timeline: {method.key}")
    mapped = {}
    for event in events:
        if event[2] == "20012":
            frame = parse_int(event[3])
            # G_MethodTrigger passes data1. Columns 6/7 are not arguments
            # to this script. The next task is read from table 605.
            if (event[4] != "80" or any(v not in ("", "0") for v in event[8:])
                    or frame + 1 < method.frames and not int(method.row[8]) & 2
                    or event is not events[-1] or any(parse_int(e[3]) > frame for e in events)):
                raise ValueError(f"unsupported script handoff: {method.key}")
            search = _compile_search(definitions, definition, method, event, frame, scale,
                                     chain=seen | {definition.key})
            mapped[event] = AreaEvent(event, search=search)
        elif event[2] == "10001":
            single = replace(definition, methods=(replace(method, events=(event,)),))
            hit = single.contact(scale)
            if hit.rotation or not any(method.damage_terms()):
                raise ValueError(f"unsupported script hit: {method.key}")
            mapped[event] = AreaEvent(event, hit.radius, hit.arc)
        elif event[2] == "20006":
            step = HealStateChange.read(definitions.manager, event, 0, method.frames)
            if not step.dispel or not step.dispel.groups or step.deferred:
                raise ValueError(f"unsupported script removal: {method.key}")
            mapped[event] = AreaEvent(event, dispel=step.dispel)
        elif event[2] not in ("10002", "20024") or not fields:
            raise ValueError(f"unsupported script event: {event[0]}")
    if fields:
        action = definitions.fields(definition.table, definition.key, scale, npc_control=True, scripted=mapped)
        if any(e.child and (e.child.bound_to_method or not all(x.collision_state for x in e.child.events))
               for e in action.events):
            raise ValueError(f"unsupported scripted field: {method.key}")
    else:
        ordered = sorted(events, key=lambda e: parse_int(e[3]))
        step = LOGIC_STEP_MS / 1000
        timing = SkillTiming(method.frames * step, tuple(parse_int(e[3]) * step for e in ordered))
        action = AreaAction(definition.key, 0, method, timing, tuple(mapped[e] for e in ordered),
                            parse_int(method.row[10]) * scale, 0, parse_int(method.row[8]), 0)
    limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
    if min(limit, repeats) <= 0:
        raise ValueError(f"invalid scripted hit limits: {method.key}")
    return replace(action, limit=limit, repeats=repeats)


def _compile_search(definitions, definition, method, event, frame, metres_per_yard, *, summoned=False, chain=None, seen=frozenset()):
    flags = parse_int(method.row[8] or "0")
    manager = definitions.manager
    if manager.table(149).row(80).cells[2] != "m_hatecontrolmodule":
        raise ValueError("unknown script 80")
    row = manager.table(605).row(parse_int(event[5])).cells
    low, high, exclude, kind, lower, upper, pick = (parse_int(v or "0") for v in row[4:11])
    attribute = None
    rank = 0
    percent = parse_int(row[13] or "0")
    scene_hate = kind == 2 and not lower and not upper and pick in (1, 3) and 0 <= exclude <= 65535
    hate_only = kind == 2 and lower > 0 and percent and row[14] in ("", "0")
    no_fallback = (scene_hate or hate_only) and row[15] == "0" and row[16] in ("", "0")
    if chain is not None:
        if (row[2] != "7" or row[3] not in ("0", "1") or not 0 <= low < high
                or not -96 < kind < 0 or lower > upper or pick not in (1, 2, 3)
                or row[12] != row[6] or exclude <= 0 or percent or row[15] != "1"
                or row[14] != row[16] or row[17] not in ("", "0")):
            raise ValueError(f"unsupported state search: {row[0]}")
        grant = SelfState.read(manager, parse_int(row[11]))
        seconds, end = FightTransition._marker(manager, exclude, allow_description=True)
        if not grant.attribute_child or grant.interval or seconds <= 0 or end:
            raise ValueError(f"unsupported search effects: {row[0]}")
        dest = parse_int(row[14])
        if dest in chain:
            raise ValueError(f"cyclic search task: {dest}")
        action = melee_action(definitions, _attack_family(definitions, dest), dest, metres_per_yard, _seen=chain)
        if not isinstance(action, (AreaAction, SkillLink)):
            raise ValueError(f"unsupported search task: {dest}")
        return ThreatSearch(definition.key, flags, parse_int(method.row[10]) * metres_per_yard, frame,
                            True, row[3] == "1", low, high, 0, action, action,
                            attribute=AttributeSearch(-kind, lower, upper, exclude, False),
                            source_state=grant, target_marker=(exclude, seconds), scene_pick=pick)
    if (not summoned and row[2].isascii() and row[2].isidentifier() and row[3] == "1"
            and high > 0 and not any((low, exclude, kind, lower, upper, percent)) and pick == 3
            and row[11] in ("", "0") and row[12] not in ("", "0") and row[15] == "1"
            and row[14] == row[16] and row[17] in ("", "0") and definition.group[23] == "4"
            and event[1] == "4" and not any(method.damage_terms())
            and all(v in ("", "0") for v in method.row[13:])):
        # Type zero compares aliases, not names or template IDs. A target
        # grant belongs to Coast, not the search event or its fallback.
        dest = parse_int(row[14])
        if definition.key in seen or dest in seen or dest == definition.key:
            raise ValueError(f"cyclic alias task: {dest}")
        action = melee_action(definitions, _attack_family(definitions, dest), dest, metres_per_yard,
                              _seen=seen | {definition.key})
        if not isinstance(action, ThreatSearch) or not action.self_target or not (
                action.npc_alias or action.attribute and action.scene_pick == 2):
            raise ValueError(f"unsupported alias successor: {dest}")
        group = parse_int(row[12])
        try:
            grant = SelfState.read(manager, group)
        except ValueError:
            seconds, end = FightTransition._marker(manager, group, allow_description=True)
            if end or seconds <= 0:
                raise ValueError(f"unsupported alias marker: {group}")
            grant = SelfState(group, seconds, 0, 0)
        if (grant.seconds <= 0 or grant.shield or grant.interval or grant.on_tick or grant.on_delete
                or grant.stamina_percent):
            raise ValueError(f"unsupported alias state lifecycle: {group}")
        return ThreatSearch(definition.key, flags, parse_int(method.row[10]) * metres_per_yard, frame,
                            False, True, 0, high, 0, action, action, self_target=True,
                            npc_alias=row[2].casefold(), npc_grant=grant)
    random_percent = (percent > 0 and row[2] == "7" and kind < 0 and pick == 2
                      and not exclude and not low and lower <= upper)
    if (row[2] not in ("1", "7") or row[3] not in ("0", "1") or low < 0 or high <= 0
            or (row[15] != "1" and not no_fallback) or any(row[i] not in ("", "0") for i in (11, 12, 17))
            or (percent and kind != 2 and not random_percent)):
        raise ValueError(f"unsupported threat search {row[0]}")
    if kind == 2 and not exclude and lower > 0 and pick in (0, 1, 3):
        # Search returns immediately after GetIndexAutoID(data1). Neither
        # data2 nor the later SetTargetID branch is reached in this case.
        rank = lower
    elif scene_hate:
        if exclude:
            manager.table(205).row(exclude)
    elif kind == 2 and not exclude and not lower and pick == 2:
        rank = 0
    elif (summoned and kind == lower == upper == 0 and pick == 2 and 0 < exclude <= 65535
          and definition.group[23] == "4"):
        manager.table(205).row(exclude)
    elif (row[2] == "7" and -96 < kind < 0 and lower <= upper and pick in (0, 2)
          and 0 <= exclude <= 65535):
        attribute = AttributeSearch(-kind, lower, upper, exclude, pick == 0)
    else:
        raise ValueError(f"unsupported threat search {row[0]}")

    def child(raw):
        skill = parse_int(raw)
        family = _attack_family(definitions, skill)
        if any(m.triggers(20012) for m in definitions[family, skill].methods):
            raise ValueError(f"nested script task {skill}")
        action = melee_action(definitions, family, skill, metres_per_yard, summoned=summoned)
        if isinstance(action, AreaAction) and action.transfers_destination:
            # Coast supplies iAimAutoid directly to SetCurTask. Only a
            # fresh NPC selection calls GetSkillTarget for a self cast.
            return replace(action, self_target=False)
        return action

    success = None if hate_only else child(row[14])
    fallback = None if no_fallback else child(row[16])
    return ThreatSearch(definition.key, flags, parse_int(method.row[10] or "0") * metres_per_yard,
                        frame, row[2] == "7", row[3] == "1", low, high, rank, success, fallback,
                        attribute=attribute, threat_percent=percent,
                        exclude=exclude if not kind or scene_hate else 0, self_target=definition.group[23] == "4",
                        first_hated=scene_hate and pick == 3, last_hated=scene_hate and pick == 1,
                        local_search=not kind, scene_pick=pick if attribute else None)


@dataclass(frozen=True)
class CounterAttack:
    weight: int
    action: AttackAction


def _state_link(definitions, definition, scale, seen):
    """A fixed state test can end this task and request a new aimed attack."""
    first, *fallback = definition.methods
    jump, = first.triggers(10006)
    skill = definition.key
    destination = parse_int(jump[7] or "0")
    if (skill in seen or destination in seen or destination <= 0 or destination == skill
            or definition.group[8] not in ("", "0") or first.frames <= 0 or jump[1] != "0"
            or jump[4] not in ("1", "2") or jump[6] != "1" or parse_int(jump[3]) != first.frames
            or any(v not in ("", "0") for v in jump[8:])
            or any(e[2] not in ("10006", "20006") and not 30000 <= int(e[2]) < 40000
                   for e in first.events)):
        raise ValueError(f"unsupported state jump: {skill}")
    dispels = []
    for event in first.triggers(20006):
        if (event[1] != "4" or event[3:6] != ("0", "0", "0")
                or any(v not in ("", "0") for v in event[7:])):
            raise ValueError(f"unsupported selector exit: {event[0]}")
        dispels.append(StateDispel.compile(definitions.manager, event, 0))
    # Within the original graph, success is terminal. The destination
    # belongs to another task with its own range, cooldown and start packet.
    terminal = (*jump[:6], "0", "0", *jump[8:])
    selector = replace(first, events=tuple(terminal if e is jump else e for e in first.events
                                           if e[2] != "20006"))
    local = definitions.with_definition(replace(definition, methods=(selector, *fallback)))
    # Validate the full fallback including its states and damage terms.
    branch = melee_action(local, definition.table, skill, scale, _seen=seen)
    family = _attack_family(definitions, destination)
    child = definitions[family, destination]
    if child.group[23] != "1" or child.group[8] not in ("", "0"):
        raise ValueError(f"unsupported state successor: {destination}")
    successor = melee_action(definitions, family, destination, scale, _seen=seen | {skill})
    if not isinstance(successor, (ContactAction, SkillSequence)) or not isinstance(branch, BranchAction):
        raise ValueError(f"unsupported state contact: {destination}")
    entry, *tail = branch.steps
    return replace(branch, steps=(replace(entry, method=first, successor=successor,
                                          exit_dispels=tuple(dispels)), *tail))


def _exit_choices(definitions, definition, scale, seen):
    """Compile a selector whose only server events jump to other skill groups."""
    method, = definition.methods
    skill = definition.key
    events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
    if (skill in seen or method.frames <= 0 or definition.group[8] not in ("", "0")
            or any(v not in ("", "0") for v in method.row[13:])):
        raise ValueError(f"unsupported exit selector {skill}")
    choices = []
    for event in events:
        if event[1:3] != ("4", "10006") or event[4] not in ("0", "1", "2") or event[6] != "1":
            raise ValueError(f"unsupported exit selection {event[0]}")
        destination = parse_int(event[7])
        if destination <= 0 or destination == skill or destination in seen:
            raise ValueError(f"cyclic exit selection {skill}")
        # Use the ordinary condition decoder with a terminal local slot.
        # A successful jump installs a separate task with its own cast.
        terminal = (*event[:6], "0", "0", *event[8:])
        test = MethodJump.read(definitions.manager, definition, 0, terminal, natural=True)
        family = _attack_family(definitions, destination)
        child = definitions[family, destination]
        if child.group[23] != "1" or child.group[8] not in ("", "0"):
            raise ValueError(f"unsupported selector target {destination}")
        successor = melee_action(definitions, family, destination, scale, _seen=seen | {skill})
        if not isinstance(successor, (ContactAction, SkillSequence)):
            raise ValueError(f"unsupported selector action {destination}")
        choices.append((test, successor))
    step = BranchStep(method, None, (), (), exit_links=tuple(choices))
    return BranchAction(skill, parse_int(method.row[10] or "0") * scale, (step,))


def _exit_link(definitions, definition, scale, seen):
    method = definition.methods[-1]
    self_cast = definition.group[23] == "4"
    jump, = method.triggers(10006)
    skill = definition.key
    kind, value, destination = (parse_int(jump[i] or "0") for i in (4, 5, 7))
    fixed = (len(definition.methods) == 1 and jump[1] == "0" and not kind and not value
             and parse_int(jump[3]) == method.frames and len(method.triggers(20006)) == 1
             and len(method.triggers(10001)) == 1 and not method.triggers(20012))
    if (skill in seen or destination <= 0 or destination == skill or method.frames <= 0
            or definition.group[23] not in ("1", "4") or definition.group[8] not in ("", "0")
            or not fixed and (jump[1] not in ("3", "4") or jump[3] not in ("", "0")) or jump[6] != "1"
            or any(v not in ("", "0") for v in jump[8:])
            or not (kind == 0 or kind == 7 and value > 0)
            or any(e[2] not in ("10001", "10002", "20018", "10006") and not (fixed and e[2] == "20006")
                   for e in method.events if not 30000 <= int(e[2]) < 40000)):
        raise ValueError(f"unsupported exit jump: {jump[0]}")
    stripped = replace(method, events=tuple(e for e in method.events if e is not jump))
    methods = (*definition.methods[:-1], stripped)
    isolated = definitions.with_definition(replace(definition, methods=methods))
    if self_cast:
        if (any(m.triggers(10006) or m.triggers(20012) for m in methods)
                or not any(e[4] == "3" for e in stripped.triggers(10001))):
            raise ValueError(f"unsupported self exit jump: {skill}")
        source = SelfAction.read(definitions.manager, isolated[definition.table, skill])
        if not source.healing_steps:
            raise ValueError(f"unsupported self exit source: {skill}")
    elif fixed:
        source = _scripted_area(isolated, isolated[definition.table, skill], scale, seen)
    else:
        source = melee_action(isolated, definition.table, skill, scale)
    if not isinstance(source, (ProjectileAction, AreaAction, ContactAction, SelfAction)):
        raise ValueError(f"unsupported exit source: {skill}")
    family = _attack_family(definitions, destination)
    child = definitions[family, destination]
    if (child.group[8] not in ("", "0") or child.group[23] not in ("1", "4")
            or any(m.triggers(20012) or m.triggers(20014) for m in child.methods)):
        raise ValueError(f"unsupported successor: {destination}")
    action = melee_action(definitions, family, destination, scale, _seen=seen | {skill})
    if fixed:
        if not isinstance(action, SelfAction) or not action.healing_steps or not all(
                isinstance(step, HealStateChange) and step.dispel for step in action.healing_steps):
            raise ValueError(f"unsupported end-frame successor: {destination}")
    elif child.group[23] == "4":
        if (not isinstance(action, AreaAction) or action.reach or action.travel
                or any(e.locked or e.child or e.line for e in action.events)):
            raise ValueError(f"unsupported self successor: {destination}")
    elif not isinstance(action, (SkillLink, SkillSequence, BranchAction, ProjectileAction, ContactAction, AreaAction)):
        raise ValueError(f"unsupported targeted successor: {destination}")
    return SkillLink(source, action, value * scale if kind == 7 else None)


def melee_action(definitions, table, skill, metres_per_yard, *, summoned=False, _seen=frozenset()):
    definition = definitions[table, skill]
    methods = tuple(m.scheduled().bind_entry_source() for m in definition.methods)
    if definitions.shadow:
        methods = tuple(m.shadow_exit() for m in methods)
    if methods != definition.methods:
        definition = replace(definition, methods=methods)
        definitions = definitions.with_definition(definition)
    if (not summoned and len(methods) == 1
            and all(30000 <= parse_int(e[2]) < 40000 for e in methods[0].events)):
        return NpcAnimation.read(definition, metres_per_yard)
    if (not summoned and len(methods) == 1 and definition.group[23:24] == ("4",)
            and methods[0].target_mask == 72 and len(methods[0].triggers(20006)) == 1):
        method, = methods
        server = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
        if (len(server) == 1 and server[0][1:6] == ("4", "20006", "0", "0", "0")
                and method.frames > 0 and method.row[8] == "34"
                and all(v in ("", "0") for v in (*method.row[13:], *definition.group[20:22]))):
            removal = HealStateChange.read(definitions.manager, server[0], 0, method.frames)
            return SelfAction(skill, method.frames, method.frames, (), 0, 0, healing_steps=(removal,))
    if (not summoned and len(methods) == 1 and definition.group[23:24] == ("1",)
            and methods[0].allows_hostile(player=True) and methods[0].triggers(20006)):
        method, = methods
        server = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
        # Aimed cast, caster-side removal. No contact, target cleanse or
        # damage roll occurs when this is the only server trigger.
        if (len(server) == 1 and server[0][1:6] == ("0", "20006", "0", "0", "0")
                and method.frames > 0 and all(v in ("", "0") for v in (*server[0][7:], *method.row[13:]))):
            event, = server
            group = parse_int(event[6])
            if SelfState.initial(definitions.manager, group) != SelfState(group, float("inf"), 0, 0):
                raise ValueError(f"unsupported initial state removal {method.key}")
            dispel = StateDispel.compile(definitions.manager, event, 0)
            return AreaAction(skill, 0, method, SkillTiming(method.frames * LOGIC_STEP_MS / 1000, (0,)),
                              (AreaEvent(event, dispel=dispel),), parse_int(method.row[10] or "0") * metres_per_yard,
                              0, parse_int(method.row[8]), 0)
    if not summoned and len(methods) >= 2 and definition.group[23:24] == ("1",):
        jumps = methods[0].triggers(10006)
        if len(jumps) == 1 and jumps[0][6] == "1" and jumps[0][4] in ("1", "2"):
            return _state_link(definitions, definition, metres_per_yard, _seen)
    if not summoned and (len(definition.methods) == 1 or definition.methods and definition.group[23:24] == ("4",)
                         and any(e[4] == "3" for e in definition.methods[-1].triggers(10001))):
        jumps = definition.methods[-1].triggers(10006)
        if (len(jumps) > 1 and definition.group[23:24] == ("1",)
                and all(e[1] == "4" and e[6] == "1" for e in jumps)):
            return _exit_choices(definitions, definition, metres_per_yard, _seen)
        if len(jumps) == 1 and jumps[0][6] == "1" and parse_int(jumps[0][7] or "0") != skill:
            return _exit_link(definitions, definition, metres_per_yard, _seen)
    if (not summoned and definition.group[23:24] == ("7",)
            and any(m.triggers(20014) for m in definition.methods)):
        try:
            return _ground_summon_variants(definitions, definition, metres_per_yard)
        except LookupError as exc:
            raise ValueError(f"missing ground summon dependency {table}/{skill}") from exc
    if summoned and len(definition.methods) == 1 and definition.methods[0].triggers(20006):
        method, = definition.methods
        event, = method.events
        group = parse_int(event[6])
        if (event[1:6] != ("0", "20006", "0", "1", "0") or group <= 0 or definition.group[23] != "1"
                or any(v not in ("", "0") for v in (*event[7:], *method.row[13:]))):
            raise ValueError(f"unsupported summon state removal {method.key}")
        definitions.manager.table(205).row(group)
        return AreaAction(skill, 0, method, SkillTiming(method.frames * LOGIC_STEP_MS / 1000, (0,)),
                          (AreaEvent(event, dispel=StateDispel.compile(definitions.manager, event, 0)),), parse_int(method.row[10]) * metres_per_yard,
                          1, parse_int(method.row[8]), 1)
    if (not summoned and len(definition.methods) == 1 and definition.group[23:24] == ("4",)
            and definition.methods[0].triggers(20014)):
        method, = definition.methods
        events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
        if any(e[2] != '20014' for e in events):
            raise ValueError(f"mixed self summon events {method.key}: {tuple(e[2] for e in events)}")
        events.sort(key=lambda e: parse_int(e[3] or '0'))  # stable within a frame
        frames = tuple(parse_int(e[3] or '0') for e in events)
        if (not 0 <= frames[0] <= frames[-1] <= method.frames or method.row[7] != "1" or method.row[11:13] != ("1", "1")
                or any(v not in ("", "0") for v in (*method.row[9:11], *method.row[13:]))):
            raise ValueError(f"unsupported self summon {skill}")
        summons = tuple(AreaEvent(e, summon=NpcSummon.read(definitions, e, metres_per_yard, at_source=True))
                        for e in events)
        tick = LOGIC_STEP_MS / 1000
        return AreaAction(skill, 0, method, SkillTiming(method.frames * tick, tuple(f * tick for f in frames)),
                          summons, 0, 0, parse_int(method.row[8]), 0, self_target=True)
    if summoned and len(definition.methods) == 1 and definition.methods[0].triggers(10007):
        action = definitions._area(definition, 0, metres_per_yard, allow_locked=True, summoned=True)
        if definition.group[23] != "1" or action.travel.mode != 6:
            raise ValueError(f"unsupported summon movement {skill}")
        hits = [action.method]
    elif (summoned and len(definition.methods) == 1 and definition.group[23] == "1"
            and definition.methods[0].triggers(10002) and not definition.methods[0].triggers(20001)):
        action = definitions.fields(table, skill, metres_per_yard, npc_control=True)
        if not all(e.child and e.child.pursuit and e.child.pursuit.end_on_arrival for e in action.events):
            raise ValueError(f"unsupported persistent summon skill {skill}")
        hits = [action.method]
    elif summoned or (len(definition.methods) == 1 and definition.methods[0].triggers(20014)
                    and definition.methods[0].triggers(10002)):
        try:
            action = _summon_fields(definitions, definition, metres_per_yard, summoned=summoned)
        except LookupError as exc:
            raise ValueError(f"missing summoned field dependency {table}/{skill}") from exc
        if not action.launches_fields:
            return action
        hits = [action.method]
    elif (definition.group[23:24] == ("1",) and len(definition.methods) == 1
            and definition.methods[0].target_mask == 1 and definition.methods[0].triggers(20024)
            and not definition.methods[0].triggers(10001) and not definition.methods[0].triggers(10002)):
        try:
            return SelfAction.barrier(definitions.manager, definition)
        except LookupError as exc:
            raise ValueError(f"missing shield stage {table}/{skill}") from exc
    elif (definition.group[23:24] == ("4",)
            and (any(e[4] == "3" or (not summoned and SelfHeal.locked_self(definition, m, e))
                     for m in definition.methods for e in m.triggers(10001))
                 or (definition.methods and definition.methods[0].target_mask == 1
                     and any(m.triggers(20024) or m.triggers(20006) for m in definition.methods)
                     and all(e[2] in ("20024", "20006") or 30000 <= int(e[2]) < 40000
                             for m in definition.methods for e in m.events)))):
        try:
            return SelfAction.read(definitions.manager, definition, definitions, metres_per_yard)
        except LookupError as exc:
            raise ValueError(f"missing self-state dependency {table}/{skill}") from exc
    elif (not summoned and len(methods) == 1 and methods[0].triggers(20012)
          and methods[0].triggers(10002) and any(e[4] == "80" for e in methods[0].triggers(20012))):
        return _scripted_area(definitions, definition, metres_per_yard, _seen)
    elif (not summoned and len(methods) > 1 and methods[0].triggers(20012)
          and methods[0].triggers(10001) and methods[0].triggers(10006)):
        trigger, = (e for method in methods for e in method.triggers(20012))
        if (trigger[1] != "0" or trigger[5] != "1" or definition.group[23] != "1"
                or any(v not in ("", "0") for v in trigger[6:])):
            raise ValueError(f"unsupported area timer arguments: {trigger[0]}")
        try:
            script = definitions.manager.table(149).row(parse_int(trigger[4])).cells
            countdown = AreaCountdown.read(definitions.manager, script)
            action = definitions.branch_action(table, skill, metres_per_yard, countdown=countdown)
        except LookupError as exc:
            raise ValueError(f"missing area timer dependency {table}/{skill}") from exc
        hits = [step.method for step in action.steps if step.method.triggers(10001)]
    elif any(method.triggers(20012) for method in definition.methods):
        try:
            if (not summoned and len(methods) == 3 and definition.group[23:24] == ("1",)
                    and methods[1].triggers(20012)):
                return _scene_spawn_sequence(definitions, definition, metres_per_yard)
            if (not summoned and len(methods) == 1 and definition.group[23:24] == ("4",)
                    and all(e[4] != "80" for e in methods[0].triggers(20012))):
                return _portal_summons(definitions, definition, methods[0], metres_per_yard)
            return _threat_search(definitions, definition, metres_per_yard, seen=_seen)
        except LookupError as exc:
            raise ValueError(f"missing script dependency {table}/{skill}") from exc
    elif any(m.triggers(20015) for m in definition.methods) and any(m.triggers(10006) for m in definition.methods):
        try:
            action = _summon_branch(definitions, definition, metres_per_yard)
        except LookupError as exc:
            raise ValueError(f"missing summon branch dependency {table}/{skill}") from exc
        hits = [step.method for step in action.steps if step.method.triggers(10001)]
    elif any(method.triggers(10006) for method in definition.methods):
        if not summoned and not definitions.shadow:
            # Ordinary NPC GetMethodData leaves negative talent references
            # intact. BeHit skips the whole triple for a nonpositive group.
            # Keep the shared raw tables and shadow resolution untouched.
            methods = tuple(m.ordinary_hit_slots() if m.triggers(10001) else m for m in definition.methods)
            if methods != definition.methods:
                definition = replace(definition, methods=methods)
                definitions = definitions.with_definition(definition)
        action = definitions.branch_action(table, skill, metres_per_yard)
        hits = [step.method for step in action.steps if step.contact and not step.contact.control
                and not step.contact.grapple]
    elif len(definition.methods) > 1:
        action = definitions.sequence(table, skill, metres_per_yard, npc_control=True)
        hits = [stage.method for _, stage in action.stages
                if isinstance(stage, ProjectileAction) or not (stage.control or stage.positioning)]
    else:
        method = definition.methods[definition.resolve_slot(None)]
        if method.triggers(20018):
            action = definitions.server_release(table, skill, metres_per_yard)
        elif method.triggers(10002) and not method.triggers(10001) and not method.triggers(10007):
            action = definitions.fields(table, skill, metres_per_yard, npc_control=True)
        elif (method.triggers(20008) or method.triggers(10002)) and method.triggers(10001):
            paired = bool(not summoned and method.triggers(20024) and method.triggers(20006)
                          and method.triggers(10010) and method.triggers(10002))
            action = definitions.area(table, skill, metres_per_yard, npc_threat=True, npc_source=paired)
        elif (method.triggers(10007) or method.triggers(10010) or len(method.triggers(10001)) > 1
              or (not summoned and method.target_mode == 1 and method.triggers(20006) and method.triggers(10001))
              or any(event[4] in ("1", "5") for event in method.triggers(10001))):
            action = definitions.area(table, skill, metres_per_yard, npc_source=True)
        else:
            action = definition.contact(metres_per_yard)
        hits = [] if isinstance(action, AreaAction) and action.transfers_destination else [method]
    for hit in hits:
        row = hit.row
        states = definitions.hit_states(hit)
        if (states and states[-1].instant and states[-1].instant.health
                and any(v not in ("", "0") for v in definition.group[9:13])):
            raise ValueError(f"unsupported conditional instant loss: {table}/{skill}")
        # The counter adapter has hostile participants only. A stat-only
        # shout can use the same columns but require friendly recipients.
        if states and not hit.target_mask & 0x48:
            raise ValueError(f"non-hostile state method: {hit.key}")
        # Contact costs must be standalone. The branch compiler handles
        # a selector cost separately. Child units never pay twice.
        if row[37] not in ("", "0"):
            if len(definition.methods) != 1 or not isinstance(action, (ContactAction, ProjectileAction, AreaAction)):
                raise ValueError(f"unsupported multi-method stamina cost {hit.key}")
            hit.stamina_cost(100)
        if row[39] not in ("", "0"):
            # Ride ranks, spirit effects and shadow actors have different
            # data sources. Only accept ordinary, scheduled NPC methods.
            if (summoned or definitions.shadow or parse_int(definition.group[8] or "0") > 9
                    or parse_int(row[39]) < -100
                    or not isinstance(action, (ContactAction, ProjectileAction, AreaAction, SkillSequence))):
                raise ValueError(f"unsupported method mana cost {hit.key}")
        # GetHate applies the signed offset (45) before the percent (46).
        # BeHit passes it to the recipient, never the attacking NPC's list.
        hate, percent = (parse_int(v or "0") for v in row[45:47])
        # GetMethodData returns ordinary NPC values directly in this range.
        # Negative references on a shadow or spirit require a separate lookup.
        ordinary = not (definitions.shadow or summoned) and min(hate, percent) >= -100000
        if hit.target_mode in (1, 4) and (ordinary or (hate >= 0 and not percent)):
            hate = percent = 0
        # Friendly methods (including healing) use the same coefficient columns.
        threat_probe = hit.scene_players and hit.triggers(20008)
        if (row[7] not in ("", "0") or not (any(hit.damage_terms()) or states or threat_probe)
                or not (row[47] or "0").isdecimal()  # visual shake, independent of hit posture
                or any(not (v or "0").isdecimal() for v in (row[48], *row[57:59]))
                or hate or percent
                or any(v not in ("", "0") for v in (*row[35:37], row[38], *row[40:45], *row[49:57], *row[59:]))):
            raise ValueError(f"unsupported melee skill {table}/{skill}/{hit.key}")
    if definition.group[23:24] == ("4",):
        # GetSkillTarget selects the caster. The enemy still participates
        # in the area probes, but does not set the cast origin or facing.
        if isinstance(action, SkillSequence):
            if any(not isinstance(stage, AreaAction) for _, stage in action.stages):
                raise ValueError(f"unsupported self projectile sequence: {skill}")
            stages = tuple((offset, replace(stage, self_target=True)) for offset, stage in action.stages)
            action = replace(action, self_target=True, stages=stages)
        elif isinstance(action, (BranchAction, AreaAction)):
            if isinstance(action, AreaAction) and any(e.locked for e in action.events):
                # Mode 4 selected the caster. A type 0/2 lock may not be
                # silently passed to the enemy currently on its hate list.
                raise ValueError(f"unsupported locked self probe: {skill}")
            action = replace(action, self_target=True)
    return action


@dataclass(frozen=True)
class AttackBand:
    beyond: float
    kind: int
    choices: tuple[CounterAttack, ...]


def _compile_choices(definitions, kind, raw, metres_per_yard, table):
    sequence = typed_value(raw, 4) if raw else ()
    if kind not in range(1, 6) or not sequence or len(sequence) % 2:
        raise ValueError(f"invalid attack selector {kind}/{raw}")
    choices = []
    for weight, skill in zip(sequence[::2], sequence[1::2]):
        if weight < 0 and kind not in (4, 5):
            raise ValueError(f"invalid melee weight: {weight}")
        if kind in (3, 5) and abs(weight) > 100:
            continue
        family = table
        if family is None:
            family = _attack_family(definitions, skill)
        try:
            action = melee_action(definitions, family, skill, metres_per_yard)
        except (ValueError, KeyError) as error:
            raise ValueError(f"attack pool member {family}/{skill}: {error}") from error
        choices.append(CounterAttack(weight, action))
    if not choices:
        raise ValueError(f"empty attack selector {kind}/{raw}")
    return tuple(choices)


def melee_choices(definitions, unit, metres_per_yard, *, table=196):
    """Compile the first type-3 pool by itself for explicitly selected encounters."""
    row = definitions.manager.table(501).row(unit).cells
    if row[2] != "3":
        raise ValueError(f"expected a type-3 pool: {unit}")
    return _compile_choices(definitions, 3, row[3], metres_per_yard, table)


def attack_bands(definitions, unit, metres_per_yard):
    """Choose the nearest valid lower band when a more distant roll misses."""
    row = definitions.manager.table(501).row(unit).cells
    near, middle, far = (as_f32(parse_int(row[i] or "0") * metres_per_yard) for i in (1, 4, 7))
    if not middle:
        middle = as_f32((near + (far or 32767.5)) / 2)
    result = []
    for pos, beyond in ((2, 0), (5, near), (8, middle)):
        kind = parse_int(row[pos] or "0")
        if kind:
            choices = _compile_choices(definitions, kind, row[pos + 1], metres_per_yard, None)
            result.append(AttackBand(beyond, kind, choices))
        elif pos == 2:
            raise ValueError(f"missing initial attack pool: {unit}")
    return tuple(result)


@dataclass(frozen=True)
class RuleOption:
    weight: int
    key: int
    bands: tuple[AttackBand, ...] = ()
    direct: AttackAction | None = None
    error: str = ""


@dataclass(frozen=True)
class FightRule:
    priority: int
    kind: int
    low: int
    high: int
    options: tuple[RuleOption, ...]

    @classmethod
    def read(cls, definitions, selection, pos, metres_per_yard):
        kind, low, high = (parse_int(v or "0") for v in selection[pos:pos+3])
        priority = parse_int(definitions.manager.table(502).row(kind).cells[1])
        values = typed_value(selection[pos+3], 4) if selection[pos+3] else ()
        if not values or len(values) % 2:
            raise ValueError(f"invalid conditional selection {selection[1]}/{pos}")
        options = []
        for weight, key in zip(values[::2], values[1::2]):
            if weight < 0:
                raise ValueError(f"invalid conditional weight {selection[1]}/{pos}")
            try:
                if key < 0:
                    if kind == 15:
                        raise ValueError("cooldown fallback cannot draw a combo")
                    bands = attack_bands(definitions, -key, metres_per_yard)
                    option = RuleOption(weight, key, bands)
                elif key:
                    table = _attack_family(definitions, key)
                    action = melee_action(definitions, table, key, metres_per_yard)
                    option = RuleOption(weight, key, direct=action)
                else:
                    option = RuleOption(weight, 0)
            except (LookupError, ValueError) as exc:
                # Keep the exact roll interval. Do not redistribute probability
                # or silently execute only the supported part of a combo.
                option = RuleOption(weight, key, error=str(exc))
            options.append(option)
        return cls(priority, kind, low, high, tuple(options))

    def matches(self, npc, target, now):
        if self.kind == 10:
            # The caster compares a float percentage, lower exclusive, upper inclusive.
            return (npc.health > 0 and npc.max_health > 0
                    and self.low < as_f32(as_f32(npc.health) * 100 / npc.max_health) <= self.high)
        if self.kind == 9:
            health, maximum, _ = target()
            return maximum > 0 and self.low < int(as_f32(as_f32(health) * 100 / maximum)) < self.high
        if self.kind in (7, 8, 16, 17):
            own = self.kind in (8, 17)
            group = self.low & 0xffff
            effects = npc.effects if own else target()[2]
            present = effects.get(group, (0, 0))[1] > now
            if own and not present:
                present = any(c.state.group == group and c.until > now for c in npc.cycles.values())
            return present == (self.kind in (7, 8))
        return self.kind in (11, 12, 13)

    def roll(self, draw):
        value = draw(100)
        total = 0
        for option in self.options:
            total += option.weight
            if total >= value:
                return option
        return None


def _draw_bands(bands, draw, in_reach):
    for band in reversed(bands):
        if band.beyond and (in_reach is None or in_reach(band.beyond)):
            continue
        slots = select_combo_slots(band.kind, (c.weight for c in band.choices), draw)
        picked = tuple(band.choices[i].action for i in slots)
        if picked:
            return picked
    return ()


def default_attack_bands(definitions, raw, metres_per_yard):
    """UseNPCSkill draws a table 500 value before expanding a negative combo ID."""
    values = typed_value(raw, 4) if raw else ()
    if len(values) == 2 and values[0] == 100 and values[1] < 0:
        return attack_bands(definitions, -values[1], metres_per_yard)
    if not values or len(values) % 2 or any(key <= 0 for key in values[1::2]):
        raise ValueError(f"unsupported default skill list {raw}")
    # Kind 1 also uses GetRand100's inclusive cumulative comparison. A
    # list with total weight above 100 still selects just one action.
    return (AttackBand(0, 1, _compile_choices(definitions, 1, raw, metres_per_yard, None)),)


def _cooldown_map(definitions, bands, rules, opening=None):
    actions = [c.action for b in bands for c in b.choices]
    if opening and opening.action:
        actions.append(opening.action)
    for rule in rules:
        for option in rule.options:
            if option.direct:
                actions.append(option.direct)
            actions.extend(c.action for b in option.bands for c in b.choices)
    timers = {}
    for action in actions:
        if isinstance(action, SkillLink):
            actions.append(action.successor)
        if isinstance(action, BranchAction):
            actions.extend(step.successor for step in action.steps if step.successor)
            actions.extend(child for step in action.steps for _, child in step.exit_links)
        if isinstance(action, SelfAction):
            for step in action.healing_steps:
                if isinstance(step, HealStateChange) and step.search:
                    actions.extend(a for a in (step.search.success, step.search.fallback) if a is not None)
        family = _attack_family(definitions, action.skill)
        group = definitions[family, action.skill].group
        cd, seconds = (parse_int(v or "0") for v in group[20:22])
        if cd > 0 and seconds > 0:
            timers[action.skill] = cd, seconds
    return timers


def drain_mana(combat, save, loss, active, actor, private, public):
    """Plan ChgMP and its private loss number against the same save as the hit."""
    attrs = read_player_attributes(save)
    spirit = primary_stat(combat, active, 2, attrs.get(5, 0) + flat_equipment_attributes(combat, save)[2])
    maximum = attrs.get(13, 0) + 10 * spirit
    if attrs.get(33) == 2 or attrs[42] == 10:
        maximum = 0
    cost = loss.amounts(0, maximum, 0)[1]
    if not cost:
        return save
    current = attrs.get(8, 0)
    remaining = max(0, current - cost)
    if current != remaining:
        save = update_player_attributes(save, {8: remaining})
        private.append(encode_player_attribute(8, remaining))
    # Underflow sets MP to zero but ChgMP returns zero to TriggerCycle.
    # An exact debit returns the full negative delta and shows a number.
    if current >= cost:
        private.append(struct.pack("<BBHIB", 0x71, 0x91, actor, cost, 7))
    percent = remaining * 100 // maximum if maximum else 0
    public.append(struct.pack("<BBHBHHHII", 0x71, 0x85, actor, 9, percent, 0, 0, 0, 0))
    return save


def periodic_loss(combat, save, loss, active, at, *, shield, down, extras=None):
    """Prepare one TriggerCycle without mutating the save, shield or send queue."""
    attrs = read_player_attributes(save)
    maximum, stamina_cap = combat._vital_limits(save, attrs, active)
    life, _, stamina = loss.amounts(maximum, 0, stamina_cap)
    private = []
    damage = shield.absorb(life) if shield else life
    additions = extra_hits(combat, active, at, life, shield)
    if extras is not None:
        extras.extend(additions)
    total = damage + sum(additions)
    hp = max(0, attrs[7] - total)
    changes = {}
    if total:
        changes[7] = hp
    # DealDamage uses ChgST(..., true). The separate column 16 drain
    # uses false, so only the first deduction can cause exhaustion.
    exhausted = False
    if not down and not any(int(b[18] or 0) for b in live_bases(combat, active, at)):
        current = attrs.get(10, 0)
        if life:
            level = combat.levels[attrs[1]]
            cost = 1 + stamina_cap * damage // (maximum + level.stamina_weight * stamina_cap // 100)
            exhausted = cost > current
            current = max(0, current - cost)
        current = max(0, current - stamina)
        if current != attrs.get(10, 0):
            changes[10] = current
    updated = update_player_attributes(save, changes) if changes else save
    private.extend(encode_player_attribute(index, value) for index, value in changes.items())
    return (updated, private, total, hp, hp * 100 // maximum), exhausted


@dataclass(frozen=True)
class FriendlyStateHit:
    frame: int
    beneficial: bool
    state: SelfState
    family: int
    priority: int
    radius: float
    limit: int


@dataclass(frozen=True)
class FightTransition(NpcAnimation):
    """A guaranteed trigger outside the periodic AI rule list."""
    marker: int = 0
    seconds: int = 0
    successor: int = 0
    action: AttackAction | None = None
    friendly_hit: FriendlyStateHit | None = None

    @staticmethod
    def _marker(manager, group, *, allow_description=False):
        state = manager.table(205).row(group).cells
        child, = typed_value(state[3], 4)
        effect = manager.table(204).row(child).cells
        if (any(v not in ("", "0") for v in (*state[13:16], state[17], *effect[3:6], *effect[8:]))
                or not allow_description and effect[7] not in ("", "0", "*")
                or state[12] not in ("", "*")):
            raise ValueError(f"not a plain timer {group}")
        return parse_int(effect[2]), parse_int(state[16] or "0")

    @classmethod
    def _friendly_contact(cls, manager, definition, event, metres_per_yard):
        # A single full-circle contact at the caster. Vanish runs phase 4
        # after the last frame, TimeLogic runs phase 0 at the specified age.
        method, = definition.methods
        group, row = definition.group, method.row
        if (method.frames <= 0 or method.target_mask != 4 or method.target_mode not in (4, 7)
                or group[5] not in ("2", "3") or row[7] not in ("", "0", "1")
                or row[8] not in ("", "0", "32", "16416") or row[14] not in ("", "0", "-1")
                or (method.target_mode == 7 and row[10] not in ("", "0"))
                or row[12] != "1" or row[20] != "100" or event[2] != "10001"
                or event[4] != "1" or event[7] != "180"
                or any(v not in ("", "0") for v in (*group[8:14], *group[15:23], *group[24:],
                           row[5], row[9], row[13], *row[15:19], *row[21:], event[6], *event[8:]))):
            return None
        if event[1] == "4":
            frame = method.frames
        elif event[1] in ("", "0"):
            frame, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
        else:
            return None
        radius = parse_int(event[5]) * metres_per_yard
        limit = parse_int(row[11] or "0")
        key = parse_int(row[19])
        family = manager.table(205).row(key).cells
        if (radius <= 0 or limit <= 0 or not 0 < key <= 65535 or family[4] not in ("-1", "19")
                or any(v not in ("", "0", "*") for v in (family[5], family[8], *family[10:21], *family[23:]))):
            return None
        children = typed_value(family[3], 4)
        if len(children) == 2:
            state = SelfState.attribute_then_heal(manager, key)
        else:
            child, = children
            data = manager.table(204).row(child).cells
            if any(v not in ("", "0") for v in (*data[3:7], *data[8:10], data[11], *data[14:])):
                return None
            if family[4] == "-1":
                duration = parse_int(data[2])
                if (duration != -1 and duration <= 0) or any(v not in ("", "0") for v in data[10:14]):
                    return None
                state = SelfState(key, float("inf") if duration == -1 else duration, 0, 0)
            else:
                state = SelfState.initial(manager, key)
                if state.amount <= 0 or not state.interval:
                    return None
        hit = FriendlyStateHit(frame, row[7] == "1", state, parse_int(family[6] or "0"),
                               parse_int(family[7] or "0"), radius, limit)
        return cls(parse_int(group[1]), method.target_mode, method.frames, parse_int(row[8] or "0"), 0,
                   friendly_hit=hit)

    @classmethod
    def direct_actions(cls, definitions, npc, metres_per_yard):
        # Direct casts do not require a normal attack pool. Several
        # appearances put trigger 3 or 6 first, even before trigger 14.
        try:
            selection = definitions.manager.table(500).row(parse_int(npc[5])).cells
        except LookupError:
            return None, None
        birth = death = None
        for pos in range(2, min(len(selection) - 3, 42), 4):
            if selection[pos] in ("", "0"):
                break
            if selection[pos] == "3" and npc[41:42] != ("1",):
                death = cls.read(definitions, selection, pos, metres_per_yard)
            elif selection[pos] == "6":
                birth = cls.read(definitions, selection, pos, metres_per_yard)
        return birth, death

    @property
    def breaks_on_entry(self):
        # BeginFight ends a current method only for InputBreakSkill == 1.
        return bool(self.flags & (1 | (1 << 16)))

    @classmethod
    def read(cls, definitions, selection, pos, metres_per_yard):
        # Do not play a cosmetic prefix of an unsupported skill. Only the
        # entry trigger has a combat task, a target and the AI cooldown map.
        try:
            weight, key = typed_value(selection[pos+3], 4)
            if weight != 100 or key <= 0:
                return None
            table = _attack_family(definitions, key)
            definition = definitions[table, key]
            mode = parse_int(definition.group[23])
            first = definition.methods[0]
            if selection[pos] == "5" and mode in (1, 4) and any(
                    not 30000 <= parse_int(e[2]) < 40000 for m in definition.methods for e in m.events):
                try:
                    action = melee_action(definitions, table, key, metres_per_yard)
                except (LookupError, ValueError):
                    action = None  # Check the dedicated timer transition below.
                if action and not isinstance(action, NpcAnimation):
                    cd, seconds = (parse_int(v or "0") for v in definition.group[20:22])
                    if cd < 0 or seconds < 0 or (cd and not seconds):
                        return None
                    # TestUseMethod checks range before scheduling only when
                    # group bit 1 is clear. TaskLogic can pursue after acceptance.
                    bounds = NpcCastRange.read(action, metres_per_yard)
                    return cls(key, mode, first.frames, parse_int(first.row[8] or "0"), bounds.maximum,
                               minimum=bounds.minimum, can_position=mode == 1 and bounds.can_position, action=action)
            method, = definition.methods
            row = method.row
            if (selection[pos] not in ("3", "5", "6", "18")
                    or any(v not in ("", "0") for v in definition.group[20:22])):
                return None
            events = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
            if mode == 1 and selection[pos] != "5" and (selection[pos] != "3" or events):
                return None
            if not events:
                return super().read(definition, metres_per_yard, death=selection[pos] == "3" and mode == 1)
            if selection[pos] == "3" and method.target_mask == 4:
                event, = events
                return cls._friendly_contact(definitions.manager, definition, event, metres_per_yard)
            if (method.frames <= 0 or row[8] != "32"
                    or any(v not in ("", "0") for v in (row[7], row[10], *row[13:]))):
                return None
            event, = events
            if (selection[pos] != "5" or mode != 4 or event[2] != "20024"
                    or any(v not in ("", "0") for v in (event[1], *event[3:5], *event[6:]))):
                return None
            marker = parse_int(event[5])
            seconds, successor = cls._marker(definitions.manager, marker)
            if (seconds > 0 and successor > 0
                    and cls._marker(definitions.manager, successor) == (-1, 0)):
                return cls(key, mode, method.frames, 32, 0, marker, seconds, successor)
        except (LookupError, ValueError):
            pass
        return None


def npc_spell_power(fight):
    """Base stat 22 for an ordinary table 88 profile, before states and scene adjustments."""
    # CNpcDataMngBase::GetFightAtb_Abs reads columns 13 and 6. The
    # precomputed summary in column 28 can be blank or disagree.
    spirit = parse_int(fight[6] or "0")
    return parse_int(fight[13] or "0") + int(spirit / 10)


@dataclass(frozen=True)
class Sentry:
    level: int
    attack: int
    factor: int
    speed: float
    choices: tuple[CounterAttack, ...]
    interval: tuple[int, int]
    pools: tuple[tuple[int, ...], ...]
    coins: tuple[int, int, int]
    critical_chance: int = 0
    spell: int = 0
    spell_critical_chance: int = 0
    choice_kind: int = 3
    ranged_bands: tuple[AttackBand, ...] = ()
    rules: tuple[FightRule, ...] = ()
    cooldowns: dict = field(default_factory=dict, hash=False)
    fallback: FightRule | None = None
    opening: FightTransition | None = None
    returning: FightTransition | None = None
    ai_group: int = 0
    ai_kind: int = 0
    shadow: bool = False
    strength: int = 0
    attack_bonus: int = 0

    def physical_power(self, combat, states, attack_delta):
        # Table 88 column 27 already includes the unmodified rating / 5.
        # Adjust only that contribution. Column 12 is flat damage and is
        # not multiplied by an attack-rating buff (GetCalPhDmg).
        base = self.level + self.strength + self.attack_bonus
        rating = self.level + primary_stat(combat, states, 0, self.strength) + self.attack_bonus + attack_delta
        rate = modifier(combat, states, 1, 16)
        if rate:
            rating = int(as_f32(rating) * as_f32(1 + rate / 10000))
        physical = self.attack + int(rating / 5) - int(base / 5) + modifier(combat, states, 0, 14)
        return max(0, physical * (10000 + modifier(combat, states, 1, 14)) // 10000)

    def scale_heal(self, manager, experience, value):
        if experience <= 0 or self.shadow:
            return value
        step = 0
        for key in range(494, 503):
            if experience < parse_int(manager.table(23).row(key).cells[1]):
                break
            step += 1
        if not step:
            return value
        kind = 1 if self.ai_kind == 4 else self.ai_kind
        rate = parse_int(manager.table(756).row(step).cells[kind + 1] or "0")
        return value * (100 + rate) // 100

    def choose(self, roll):
        """Single-roll entry for callers with a one-group pool."""
        if self.choice_kind != 1 and (self.choice_kind != 3 or sum(c.weight for c in self.choices) > 100):
            raise ValueError("multi-step pool requires draw_combo")
        actions = self.draw_combo(lambda n: roll)
        return actions[0] if actions else None

    def draw_combo(self, draw, in_reach=None):
        if not self.choices and not self.ranged_bands:
            return ()
        bands = (AttackBand(0, self.choice_kind, self.choices), *self.ranged_bands)
        return _draw_bands(bands, draw, in_reach)

    def cooldown(self, action):
        if isinstance(action, SkillLink):
            action = action.source
        if isinstance(action, SelfAction):
            return action.cooldown_group, action.cooldown
        return self.cooldowns.get(action.skill, (0, 0))

    @staticmethod
    def stamina_cost(npc, action):
        if isinstance(action, SkillLink):
            action = action.source
        if isinstance(action, BranchAction) and action.steps and action.steps[0].entry:
            return action.steps[0].method.stamina_cost(npc.max_stamina)
        if isinstance(action, SelfAction) and action.cost_method:
            return action.cost_method.stamina_cost(npc.max_stamina)
        if isinstance(action, (ContactAction, ProjectileAction, AreaAction)):
            return action.method.stamina_cost(npc.max_stamina)
        return 0

    def mana_cost(self, npc, action, now, combat):
        # TestUseSkill sums costs across the whole group. A subsequent
        # UseSkill deducts only the current method, never each projectile.
        if self.shadow:
            return 0
        if isinstance(action, SkillLink):
            action = action.source
        if isinstance(action, SkillSequence):
            return sum(self.mana_cost(npc, stage, now, combat) for _, stage in action.stages)
        if not isinstance(action, (ContactAction, ProjectileAction, AreaAction)):
            return 0
        row = action.method.row
        if len(row) <= 39 or row[39] in ("", "0"):
            return 0
        cost = parse_int(row[39])
        if cost < 0:
            cost = -cost * npc.max_mana // 100
        return adjusted_mana_cost(combat, live_effects(npc.effects, now), cost)

    @staticmethod
    def states_allow(combat, npc, skill, now, target):
        cache = getattr(combat, "npc_cast_states", None)
        if cache is None:
            return True  # Isolated cost/choice tests do not own a world catalog.
        if skill not in cache:
            cache[skill] = NpcCastStates.read(combat.definitions, skill)
        return cache[skill].allows(npc, now, target)

    def attempt(self, npc, action, now, draw, *, combat=None, target=None):
        def ready(action):
            group, _ = self.cooldown(action)
            return not group or npc.skill_cooldowns.get(group, 0) <= now

        def eligible(action):
            if not self.states_allow(combat, npc, action.skill, now, target):
                return False
            cost = self.stamina_cost(npc, action)
            mana = self.mana_cost(npc, action, now, combat)
            return (not cost or npc.stamina >= cost) and (not mana or npc.mana >= mana)

        # Stamina (0x90) and mana (0x8f) checks precede cooldown.
        # Neither error enters the trigger-15 cooldown fallback.
        if not eligible(action):
            return None
        if ready(action):
            return action
        # TestUseSkill returns 0x9e on cooldown. Trigger 15 gets one
        # direct attempt, without restarting or clearing the combo.
        alternate = self.fallback.roll(draw) if self.fallback else None
        if alternate and alternate.direct and eligible(alternate.direct) and ready(alternate.direct):
            return alternate.direct
        return None

    def next_attack(self, npc, queue, target, now, draw, in_reach, *, combat=None):
        def take():
            return self.attempt(npc, queue.popleft(), now, draw, combat=combat, target=target) if queue else None

        for rule in self.rules:
            if not rule.matches(npc, target, now):
                continue
            option = rule.roll(draw)
            if not option or not option.key:
                continue
            if option.key < 0:
                # Existing combo entries win over any new pool, including
                # when the caster entered another HP interval mid-combo.
                if not queue:
                    queue.extend(_draw_bands(option.bands, draw, in_reach))
                action = take()
                if action:
                    return action
            elif option.direct:
                action = self.attempt(npc, option.direct, now, draw, combat=combat, target=target)
                if action:
                    return action
        if not queue:
            queue.extend(self.draw_combo(draw, in_reach))
        return take()

    def hit_damage(self, combat, attack, luck, defense, attack_delta, mitigation, critical,
                   attacker_states, defending, critical_resist, *, channels, base_resistance=0):
        defense = max(0, defense - modifier(combat, attacker_states, 0, 45))
        resistance = spell_resistance(combat, defending, base_resistance)
        resistance = max(0, resistance - modifier(combat, attacker_states, 0, 46))
        spell = max(0, self.spell + modifier(combat, attacker_states, 0, 22))
        row = attack.method.row
        if not any(attack.method.damage_terms()) and (combat.definitions.hit_states(attack.method)
                                                       or getattr(attack, 'grapple', None)
                                                       or attack.method.scene_players and attack.method.triggers(20008)):
            return 0  # A state-only hit still goes through guard.
        critical_method = tuple(int(row[i] or 0) if i < len(row) else 0 for i in (48, 57, 58))
        physical = self.physical_power(combat, attacker_states, attack_delta)
        hit = attack.method.percentage_damage(
            level=self.level, luck=luck, physical_power=physical,
            spell_power=spell, defense=defense, resistance=resistance, physical_factor=self.factor,
            spell_factor=combat.levels[self.level].spell_factor,
            critical_chances=(self.critical_chance, self.spell_critical_chance), critical_method=critical_method,
            attacking=attacker_states, defending=defending,
            critical_resist=critical_resist, output_bonus=mitigation)
        damage = hit.resolve(combat, critical, channels=channels,
                             reduction_bonus=modifier(combat, defending, 1, 39))
        # BeHit doubles the combined hit before guard and absorption. This
        # comes from the executed method, not from passing a chance test.
        if damage is not None and int(row[8] or 0) & (1 << 17):
            damage *= 2
        # Per-channel immunity removes damage. Only complete immunity
        # bypasses the method's state slots.
        if damage is None and channels is not None and combat.definitions.hit_states(attack.method):
            return 0
        return damage

    def strike(self, combat, attack, save, pending, now, luck, *, guarding=None, mitigation=0,
               attack_delta=0, hp_bonus=0, defense_bonus=0, defense_percent=0, states=(), shield=None,
               critical=None, attacker_states=(), channels=(True, True), extras=None):
        attrs = read_player_attributes(save)
        gear = flat_equipment_attributes(combat, save)
        toughness = primary_stat(combat, states, 3, attrs[6] + gear[3])
        resistance = 4 * (attrs[6] + gear[3] + primary_rate_delta(combat, states, 3, attrs[6] + gear[3]))
        defense = 2 * toughness + gear[15] + defense_bonus
        defense = max(0, defense * (10000 + defense_percent) // 10000)
        damage = self.hit_damage(combat, attack, luck, defense, attack_delta, mitigation, critical,
                                 attacker_states, states, resistance, channels=channels)
        if damage is None:
            return None
        blocked = combat.block_hit(save, pending, now, damage, attack.flags, states, guarding=guarding)
        if blocked is not None:
            updated, stamina = blocked
            return updated, [stamina] if stamina else [], None, attrs[7], 0
        incoming = damage
        if shield:
            damage = shield.absorb(damage)
        additions = extra_hits(combat, states, now, incoming, shield)
        if extras is not None:
            extras.extend(additions)
        total = damage + sum(additions)
        if not total:
            return save, [], 0, attrs[7], 0
        hp = max(0, attrs[7] - total)
        updated = update_player_attribute(save, 7, hp)
        private = [encode_player_attribute(7, hp)]
        if attrs.get(33) == 2:
            rage = min(attrs[14], attrs.get(9, 0) + 2 * damage // combat.levels[attrs[1]].rage_divisor)
            if rage != attrs.get(9, 0):
                updated = update_player_attribute(updated, 9, rage)
                private.append(encode_player_attribute(9, rage))
        limit = (attrs[4] + gear[1]) * 10 + attrs.get(12, 0) + hp_bonus
        return updated, private, total, hp, hp * 100 // limit

    @classmethod
    def read(cls, definitions, npc, fight, metres_per_yard, *, practice=False, boss=False, summoned=False, companion=False):
        def row(table, key):
            return definitions.manager.table(table).row(int(key)).cells

        if npc[41:42] == ("1",):
            definitions = SkillCatalog(definitions.manager, shadow=True)
        ai = row(505, npc[3])
        appearance = row(83, npc[5])
        selection = row(500, npc[5])
        # Init stores the column of trigger 14 independently from all
        # other conditions. Only the specialised summon and training
        # layouts below require it to be the first slot.
        default = None
        triggers = []
        for pos in range(2, min(len(selection) - 3, 42), 4):
            if selection[pos] in ("", "0"):
                break
            triggers.append(parse_int(selection[pos]))
            if selection[pos] == "14":
                default = pos
        # Both ordinary and elite templates use the same trigger-14
        # selector. Keep the original AI kind for rate and interval data.
        allowed = ("3",) if boss or summoned and not companion else ("1",) if companion else ("1", "2")
        # An auxiliary actor can have only conditional slots. Its default
        # column stays zero. Never make its first condition unconditional.
        conditions = (7, 8, 9, 10, 11, 12, 13, 16, 17)
        conditional_only = (boss and not (practice or summoned) and default is None and bool(triggers)
                            and all(kind in conditions for kind in triggers))
        if ai[2] not in allowed or (default is None and not conditional_only):
            raise ValueError("unsupported ordinary enemy skill selection")
        if practice or summoned:
            probability, unit = typed_value(selection[default + 3], 4)
            if default != 2 or probability != 100:
                raise ValueError("unsupported training or summon selection")
        if companion:
            # Ordinary summoned NPCs have their own default, conditional
            # and cooldown-fallback actions. Resolve the entire graph.
            if (not summoned or selection[6] != "10" or selection[10] != "15"
                    or any(v not in ("", "0") for v in selection[14:])):
                raise ValueError(f"unsupported companion selection {selection[1]}")
            options = selection[5:14:4]
            for index, option in enumerate(options):
                _, key = typed_value(option, 4)
                keys = [key]
                if index == 0 and key < 0:
                    pool = row(501, -key)
                    keys = [k for raw in pool[3:10:3] if raw for k in typed_value(raw, 4)[1::2]]
                for child in keys:
                    skill = definitions[_attack_family(definitions, child), child]
                    if any(m.triggers(t) for m in skill.methods for t in (10006, 20012, 20014, 20015)):
                        raise ValueError(f"nested companion skill {child}")
            bands = (attack_bands(definitions, -unit, metres_per_yard) if unit < 0 else
                     (AttackBand(0, 3, _compile_choices(definitions, 3, selection[5], metres_per_yard, None)),))
        elif summoned:
            on_create = selection[6:10] == ("6", "", "", selection[5])
            if unit <= 0 or any(v not in ("", "0") for v in selection[10 if on_create else 6:]):
                raise ValueError("expected a single summon search")
            definition = definitions[_attack_family(definitions, unit), unit]
            attack = _threat_search(definitions, definition, metres_per_yard, summoned=True)
            if on_create != attack.local_search:
                raise ValueError("unsupported initial summon search")
            bands = (AttackBand(0, 3, (CounterAttack(100, attack),)),)
        elif practice:
            if unit >= 0:
                raise ValueError("training requires an ordinary attack pool")
            bands = attack_bands(definitions, -unit, metres_per_yard)
        elif conditional_only:
            bands = ()
        else:
            bands = default_attack_bands(definitions, selection[default + 3], metres_per_yard)
        rules = []
        fallback = opening = returning = None
        if not practice:
            # Init reads at most ten slots, ending at the first empty trigger.
            for pos in range(2, min(len(selection) - 3, 42), 4):
                kind = parse_int(selection[pos] or "0")
                if not kind:
                    break
                if kind == 5 and not definitions.shadow:
                    opening = FightTransition.read(definitions, selection, pos, metres_per_yard)
                elif kind == 18:
                    returning = FightTransition.read(definitions, selection, pos, metres_per_yard)
                elif kind == 15:
                    fallback = FightRule.read(definitions, selection, pos, metres_per_yard)
                elif kind in conditions:
                    rules.append(FightRule.read(definitions, selection, pos, metres_per_yard))
            rules.sort(key=lambda r: r.priority)
        all_rules = [*rules, fallback] if fallback else rules
        if conditional_only and any(opt.error for rule in rules for opt in rule.options):
            raise ValueError(f"incomplete conditional selection {selection[1]}")
        if companion and any(not opt.direct for rule in all_rules for opt in rule.options):
            raise ValueError(f"incomplete companion rules {selection[1]}")
        cooldowns = _cooldown_map(definitions, bands, all_rules, opening) if not practice else {}
        level = parse_int(fight[1])
        physical_crit, spell_crit = npc_chances(fight)
        return cls(level, parse_int(fight[27]), parse_int(row(33, level)[8]), parse_float(appearance[38]) / 1000,
                   bands[0].choices if bands else (), (parse_int(ai[5]), parse_int(ai[6])),
                   () if practice else tuple(tuple(typed_value(npc[i], 4)) for i in (18, 19) if npc[i]),
                   (0, 0, 0) if practice else tuple(parse_int(npc[i] or "0") for i in (15, 16, 17)),
                   physical_crit, npc_spell_power(fight), spell_crit, bands[0].kind if bands else 3, bands[1:],
                   tuple(rules), cooldowns, fallback, opening, returning, parse_int(npc[8] or "0"),
                   parse_int(ai[2]), npc[41:42] == ("1",), parse_int(fight[4] or "0"), parse_int(fight[11] or "0"))


class DropTables:
    """Item-rand tables use a million-point roll and two distinct item namespaces."""

    def __init__(self, manager):
        self.pools = manager.table(49)
        self.items = manager.table(41)
        self.derive = manager.table(56)
        self.templates = manager.table(57)
        self.classes = defaultdict(list)
        for record in self.items.records:
            cells = record.cells
            if cells[3] and cells[3] != "0":
                self.classes[parse_int(cells[3])].append(parse_int(cells[0]))

    def _derive(self, item, draw):
        # RandDeriveItem falls back to the mother item for an empty replacement.
        if item not in self.derive.by_key:
            return item
        choices = self.derive.row(item).cells
        values = typed_value(self.templates.row(parse_int(choices[2])).cells[2], 4)
        roll = draw(1_000_000)
        for weight, index in zip(values[::2], values[1::2]):
            if roll < weight:
                return parse_int(choices[2 + index] or "0") or item
            roll -= weight
        return item

    def _pool(self, key, draw):
        cells = self.pools.row(key).cells
        low, high = parse_int(cells[2]), parse_int(cells[3])
        for _ in range(low if low == high else low + draw(high - low + 1)):
            roll = draw(1_000_000)
            cumulative = 0
            for pos in range(4, min(len(cells) - 2, 34), 3):
                if not cells[pos]:
                    break
                kind, value, weight = map(parse_int, cells[pos:pos + 3])
                cumulative += weight
                if roll > cumulative:
                    continue
                if kind == 2:
                    members = self.classes.get(value)
                    if not members:
                        break
                    value = members[draw(len(members))]
                elif kind != 1:
                    break
                if value:
                    yield self._derive(value, draw)
                break

    def roll(self, enemy, draw=secrets.randbelow):
        result = []
        for pool in enemy.pools:
            # A leading zero executes every following row. Otherwise pick one.
            keys = pool[1:] if pool[0] == 0 else (pool[draw(len(pool))],)
            for key in keys:
                for item in self._pool(key, draw):
                    limit = parse_int(self.items.row(item).cells[34] or "1")
                    for i, (template, quantity) in enumerate(result):
                        if template == item and quantity < limit:
                            result[i] = item, quantity + 1
                            break
                    else:
                        result.append((item, 1))
        chance, low, high = enemy.coins
        if chance and draw(100) < chance:
            amount = low if low == high else low + draw(high - low + 1)
            if amount:
                result.append((MONEY, amount))
        return tuple(result)
