"""Resolve skill -> ordered methods -> local trigger rows for a specific table family."""

import math
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from field_combat import NpcSummon, SceneSpawn, ThreatSearch

from combat_effects import AreaCountdown, AttributeStack, ContactLoss, CountdownReduction, StateCounter, StateDispel, SelfState, VitalLoss, timed_hit_child
from method_groups import GROUP_TABLES, method_unit
from read_table import parse_float, parse_int, typed_value
from resident_world_clock import LOGIC_STEP_MS
from skill_runtime import CastTimes, DamagePart, FlightSpec, PursuitSpec, SkillHit, SkillTiming, TargetShift, as_f32, in_arc, in_scope_3d, method_heading, method_random, select_targets, travel_delay, trigger_frames


def _interval_switches(events, lifetime, kind):
    """Index fixed-frame DisableTrigger calls by the exact interval trigger ID."""
    targets = {e[0]: e[1:3] for e in events if not 30000 <= parse_int(e[2]) < 40000}
    switches = {}
    for event in events:
        if event[2] != "10005":
            continue
        # A copied switch can name another unit's trigger (8142 names
        # 40147). It must not affect an unrelated local interval.
        if event[4] not in targets:
            continue
        if (event[1] != "0" or targets[event[4]] != ("1", kind) or event[5] not in ("", "0", "1")
                or any(v not in ("", "0") for v in event[6:])):
            raise ValueError(f"unsupported trigger switch {event[0]}")
        frame, = trigger_frames(0, parse_int(event[3] or "0"), lifetime)
        switches.setdefault(event[4], {})[frame] = event[5] == "1"
    return switches


def _enabled_frames(event, lifetime, switches):
    gates = switches.get(event[0], {})
    for frame in trigger_frames(parse_int(event[1] or "0"), parse_int(event[3] or "0"), lifetime):
        # Fixed events run first. For multiple writes at the same age, the
        # last one in table order wins, including on the creation frame.
        last = max((at for at in gates if at <= frame), default=None)
        if last is None or not gates[last]:
            yield frame


def _hit_arc(event):
    # CMethodBase::HitDetection case 2 fixes the half angle at 180 degrees
    # for IsDIR3 and IsDIR3D. Ordinary locked and area probes use column 7.
    return 180 if event[4] == "2" else parse_int(event[7] or "0")


def scope_vertical_limit(trigger, metres_per_yard):
    """Type 1 IsScope3D half-height in local space, not a complete hit test."""
    if trigger[2] != '10001' or trigger[4] != '1':
        raise ValueError('expected type 1 scope')
    # IsScope scans one signed decimal prefix into an initially zero int.
    # IsScope3D substitutes three yards for zero, including failed scans.
    text = trigger[8] if len(trigger) > 8 else ''
    match = re.match(r'\s*([+-]?[0-9]+)', text, re.ASCII)
    height = int(match[1]) if match else 0
    if not -(1 << 31) <= height < (1 << 31):
        raise ValueError('scope height outside signed int range')
    return as_f32((height or 3) * .5 * as_f32(metres_per_yard))


def _terrain_bypass(event, npc):
    # IsScope2D skips TestLineTarget2 for type 1 with column 11 set.
    # Geometry and all other trigger flags still need validation.
    bypass = npc and event[4] == "1" and event[11:12] == ("1",)
    extra = (*event[8:11], *event[12:]) if bypass else event[8:]
    if any(v not in ("", "0") for v in extra):
        raise ValueError(f"unsupported area trigger: {event[0]}")
    return bypass


def _hit_rotation(event):
    rotation = parse_int(event[6] or "0")
    if not 0 <= rotation < 360:
        raise ValueError(f"unsupported hit rotation: {event[0]}")
    return rotation


@dataclass(frozen=True, slots=True)
class SkillMethod:
    key: int
    row: tuple
    events: tuple[tuple, ...]
    target_mask: int = 0x48
    target_mode: int = 0
    queued_end: int | None = None
    npc_positioning: bool = True
    car_source: bool = False

    def bind_entry_source(self):
        """Compile SetSrcFinalObjID without replacing the original attacker."""
        switches = self.triggers(10012)
        if not switches:
            return self
        if len(switches) != 1:
            raise ValueError(f"multiple source changes: {self.key}")
        switch, = switches
        # Position preparation may precede this event. Never move the
        # switch ahead of a contact, unit creation or conditional jump.
        before = self.events[:self.events.index(switch)]
        # Trigger passes only parameter 4. A skill_* socket in column 8
        # is client data, not a different seat or a delay.
        if (switch[4] not in ("0", "1")
                or any(v not in ("", "0") for v in (switch[1], switch[3], *switch[5:8], *switch[9:]))
                or any(e[2] not in ("10010", "10007") and not 30000 <= int(e[2]) < 40000 for e in before)):
            raise ValueError(f"unsupported source switch: {switch[0]}")
        return replace(self, events=tuple(e for e in self.events if e is not switch), car_source=switch[4] == "1")

    def final_source(self, caster, ride=None):
        return ride.car_actor if self.car_source and ride and ride.car_actor else caster

    def unit_parent(self, binding, caster, target, *, ride=None, creator=None):
        """Unit column 19 controls attachment, independent of damage credit."""
        if binding == 0:
            return self.final_source(caster, ride)
        if binding == 1:
            return target
        if binding == 2:
            return creator
        raise ValueError(f"unsupported unit parent: {binding}")

    def scheduled(self):
        """The next fixed event is dispatched before TimeLogic checks timeout."""
        duration = self.frames
        if duration <= 0:
            return self
        fixed = []
        for e in self.events:
            if 30000 <= parse_int(e[2]) < 40000:
                continue
            if e[1] == "1":
                return self  # Interval wakes can end the method before a late fixed event.
            if e[1] in ("", "0"):
                fixed.append(parse_int(e[3] or "0"))
        if not fixed or max(fixed) <= duration:
            return self
        # CalcNextTimeEvent scans the pending fixed list. Once a wake
        # reaches the nominal timeout, only that frame's events can run.
        if fixed != sorted(fixed) or len({f for f in fixed if f >= duration}) != 1:
            raise ValueError(f"unreachable fixed trigger in method {self.key}")
        return replace(self, queued_end=fixed[-1])

    def allows_hostile(self, *, player):
        return bool(self.target_mask & (0x40 if player else 8))

    @property
    def frames(self):
        return self.queued_end if self.queued_end is not None else parse_int(self.row[6] or "0")

    def triggers(self, kind):
        return tuple(e for e in self.events if e[2] == str(kind))

    def target_shift(self):
        """Compile only hit-phase transfers for the current victim and ordinary pushes."""
        transfers = [e for e in self.triggers(20026) if e[1] == "2"]
        if self.row[16] in ("3", "4"):
            yards = parse_int(self.row[17] or "0")
            if transfers or yards <= 0:
                raise ValueError(f"unsupported displacement: {self.key}")
            down_frames = parse_int(self.row[18] or "0") if self.row[16] == "4" else None
            return TargetShift("push", yards, down_frames)
        if not transfers:
            return None
        transfer, = transfers
        who, where = (parse_int(v or "0") for v in transfer[4:6])
        if (who, where) == (1, 0):
            return TargetShift("source")
        if (who, where) == (2, 1):
            area, = self.triggers(10010)
            if not any(parse_int(v or "0") for v in area[1:2] + area[3:7]):
                return TargetShift("area", parse_int(area[7]))
        raise ValueError(f"unsupported on-hit relocation: {self.key}")

    def direct_hit(self):
        """One contact, no secondary server triggers. Never discard an unhandled missile."""
        server = [e for e in self.events if not 30000 <= parse_int(e[2] or "0") < 40000]
        if (len(server) != 1 or server[0][2] != "10001" or server[0][1] not in ("", "0")
                or server[0][4] not in ("", "0", "2")):
            raise UnsupportedDirectHit(self, server)
        return server[0]

    def shadow_exit(self):
        # CMethodBase::Jump, case 7. For shadow NPCs these two attack
        # destinations always fail the test, even on a touching target.
        events = tuple(e for e in self.events if not (
            e[1:5] == ("4", "10006", "0", "7") and e[6] == "1" and e[7] in ("2001", "3001")
            and all(v in ("", "0") for v in e[8:])))
        return self if events == self.events else replace(self, events=events)

    @property
    def scene_players(self):
        return any(e[4] == "5" for e in self.triggers(10001))

    def ordinary_hit_slots(self):
        """Resolve talent placeholders for an ordinary NPC without altering the raw catalog."""
        row = self.row
        for i in range(19, min(31, len(row) - 2), 3):
            if -19999 <= parse_int(row[i] or "0") <= -10001:
                row = (*row[:i], "0", "0", "0", *row[i + 3:])
        return self if row is self.row else replace(self, row=row)

    def stamina_cost(self, maximum):
        """GetMethodCostData column 37 uses negative percentages of attribute 15."""
        value = parse_int(self.row[37] or "0") if len(self.row) > 37 else 0
        return value if value >= 0 else (-value * maximum) // 100

    def damage_terms(self):
        """Physical base and coefficient, then spell base and coefficient."""
        values = self.row[31:35]
        if len(values) != 4 or not all((v or "0").isdecimal() for v in values):
            raise ValueError(f"unresolved damage terms in method {self.key}")
        return tuple(parse_int(v or "0") for v in values)

    def contact_damage(self, **attributes):
        self.direct_hit()
        return self.percentage_damage(**attributes)

    def percentage_damage(self, *, level, luck, physical_power, spell_power, defense, resistance,
                          physical_factor, spell_factor, scaling=100, critical_chances=(0, 0), critical_resist=0,
                          attacking=(), defending=(), output_bonus=0, critical_method=(0, 0, 0)):
        # Only the direct damage channels. AI, targeting, states and crowd
        # control remain decisions of the caller, never implicit side effects.
        base, melee, magic_base, spell = self.damage_terms()
        if not (base or melee or magic_base or spell):
            raise ValueError(f"no damage channels in method {self.key}")
        # BeHit opens a channel when either column is present. A zero
        # coefficient preserves physical base but scales the whole spell to
        # zero. Both channels still take their own critical roll.
        physical_part = spell_part = None
        if base or melee:
            physical_part = DamagePart(physical_power, base, melee, defense, physical_factor, critical_chances[0])
        if magic_base or spell:
            spell_part = DamagePart(spell_power, magic_base, spell, resistance, spell_factor,
                                    critical_chances[1], scaling)
        return SkillHit(level=level, luck=luck, physical=physical_part, spell=spell_part,
                        attacking=attacking, defending=defending, critical_resist=critical_resist,
                        method=critical_method, output_bonus=output_bonus)

    def contact_timing(self):
        hit = self.direct_hit()
        step = LOGIC_STEP_MS / 1000
        return SkillTiming(self.frames * step, (parse_int(hit[3] or "0") * step,))


@dataclass(frozen=True, slots=True)
class ContactAction:
    """A resolved method, independent of who chose it or owns the target."""
    skill: int
    slot: int
    method: SkillMethod
    timing: SkillTiming
    reach: float
    radius: float
    arc: int
    flags: int
    rotation: int = 0

    def connects(self, origin, aim, yaw, in_range):
        return in_range(self.radius) and (in_arc(origin, aim, yaw + self.rotation, self.arc) or in_range(0))


@dataclass(frozen=True, slots=True)
class ProjectileAction:
    """A locked 20018 unit that schedules exactly one delayed type-2 contact."""
    skill: int
    slot: int
    method: SkillMethod
    timing: SkillTiming
    reach: float
    radius: float
    flags: int
    travel_per_step: float
    at_target: bool
    follows_target: bool

    def travel_delay(self, distance):
        return travel_delay(distance, self.travel_per_step)

    @staticmethod
    def impact_time(epoch, release, travel):
        # Add integral frames before returning to the monotonic clock.
        step = LOGIC_STEP_MS / 1000
        return epoch + round((release - epoch + travel) / step) * step

    @classmethod
    def read(cls, manager, skill, slot, method, metres_per_yard):
        # 20017 builds a type-2 probe. A higher distinct-target ceiling
        # on the parent cannot turn one locked unit into an area attack.
        release, = [e for e in method.events if not 30000 <= parse_int(e[2] or "0") < 40000]
        if method.row[12] != "1":
            raise ValueError(f"unsupported single delayed attack: {method.key}")
        return cls.from_release(manager, skill, slot, method, metres_per_yard, release)

    @classmethod
    def from_release(cls, manager, skill, slot, method, metres_per_yard, release, *, collision=False):
        """One 20018 creates one independent 20017 even in a multi-shot method."""
        anchor = parse_int(release[7] or "0")
        # G_GetInitPos pairs 0/1 on the source and 2/3 on the victim.
        # A socket name in column 8 affects the client attachment only.
        if (release[2] != "20018" or release[6] != "1" or anchor not in range(4)
                or min(parse_int(v or "0") for v in method.row[11:13]) <= 0
                or parse_int(release[1] or "0") != (2 if collision else 0)
                or any(v not in ("", "0") for v in (release[5], *release[9:]))):
            raise ValueError(f"unsupported delayed attack: {method.key}")
        delay, speed, travel, unit = projectile_trigger(manager, release, single=True)
        reach = parse_int(method.row[10] or "0") * metres_per_yard
        radius = parse_int(travel[5] or "0") * metres_per_yard
        duration = method.frames * (LOGIC_STEP_MS / 1000)
        if collision and (anchor not in (2, 3) or delay or parse_int(release[3] or "0")):
            raise ValueError(f"unsupported collision projectile: {method.key}")
        if min(speed, radius, reach) <= 0 or not 0 <= delay <= duration:
            raise ValueError(f"invalid delayed attack: {method.key}")
        return cls(skill, slot, method, SkillTiming(duration, (delay,)), reach, radius,
                   parse_int(method.row[8] or "0"), speed, anchor in (2, 3),
                   parse_int(unit[10] or "0") > 0)


def projectile_trigger(manager, release, *, single=False):
    """Resolve the child in its own bank, including the child's trigger delay."""
    unit_id = parse_int(release[4])
    unit, event_table = method_unit(manager, unit_id)
    events = manager.table(event_table)
    children = [events.row(k).cells for k in typed_value(unit[2], 4)]
    travel, = [e for e in children if e[2] == "20017"]
    # The server builds the delayed probe from speed and radius, skipping
    # the socket descriptor at columns 6..8. Keep rejecting other payloads.
    if single and (len(children) != 1 or unit[3] not in ("", "0") or unit[19] != "1"
                   or any(v not in ("", "0") for v in (*unit[12:19], *unit[20:], travel[1], *travel[9:]))):
        raise ValueError(f"unsupported delayed unit: {unit_id}")
    frames = parse_int(release[3] or "0") + parse_int(travel[3] or "0")
    speed = as_f32(parse_int(travel[4]) / 10000) or as_f32(.01)
    return frames * (LOGIC_STEP_MS / 1000), speed, travel, unit


@dataclass(frozen=True, slots=True)
class Grapple:
    destination: int
    max_frames: int
    group: int
    begin: int
    end: int
    scale: int
    extra: int


@dataclass(frozen=True, slots=True)
class AreaEvent:
    trigger: tuple
    radius: float = 0
    arc: int = 0
    unit: tuple | None = None
    child: "AreaAction | None" = None
    line: "GroundLine | None" = None
    rotation: int = 0
    self_state: SelfState | None = None
    threat_delta: int | None = None
    on_contact: "AreaAction | ProjectileAction | None" = None
    launch_from_source: bool = False
    launch_at_contact: bool = False
    contact_loss: ContactLoss | None = None
    collision_state: "HitState | None" = None
    after_hit: "HitState | None" = None
    target_marker: tuple[int, int] | None = None
    target_stack: AttributeStack | None = None
    summon: "NpcSummon | None" = None
    search: "ThreatSearch | None" = None
    scene_spawn: "SceneSpawn | None" = None
    countdown: AreaCountdown | None = None
    state_rank: tuple[int, int] | None = None
    death_reason: int | None = None
    dispel: StateDispel | None = None
    counter: StateCounter | None = None
    dismiss: tuple[int, int, int] | None = None
    heal_percent: int = 0
    heal_amount: int = 0
    grapple: Grapple | None = None
    release_grapple: bool = False
    contact_defense: SelfState | None = None
    contact_threat: int = 0
    threat_percentage: bool = False
    threat_guards: tuple["MethodJump", ...] = ()
    projectile: ProjectileAction | None = None
    delivery: FlightSpec | None = None
    target_rage: int = 0
    dismount: bool = False
    ignores_terrain: bool = False
    segment_length: float = 0
    sample_at_launch: bool = False

    @property
    def retire_source(self):
        return self.death_reason is not None

    @classmethod
    def ground_segment(cls, trigger, scale):
        if (len(trigger) <= 8 or not trigger[8].isdigit() or trigger[6] not in ("", "0")
                or any(v not in ("", "0") for v in trigger[9:])):
            raise ValueError(f"unsupported segment parameters: {trigger[0]}")
        length = parse_int(trigger[8]) * scale
        radius, arc = parse_int(trigger[5] or "0") * scale, _hit_arc(trigger)
        if min(length, radius, arc) <= 0 or arc > 180:
            raise ValueError(f"unsupported ground segment: {trigger[0]}")
        return cls(trigger, radius, arc, segment_length=length)

    def covers_segment(self, origin, yaw, target, caster_size, target_size):
        # Only actual overlap with the source bypasses the angle check.
        # Touching the middle of the segment is insufficient.
        if math.dist(origin[::2], target[::2]) <= caster_size + target_size:
            return True
        bearing = method_heading(origin, target)
        if abs((bearing - yaw - self.rotation + 180) % 360 - 180) > self.arc:
            return False
        distance = self.ground_distance(origin, yaw, target)
        return as_f32(as_f32(distance - caster_size) - target_size) <= self.radius

    def ground_distance(self, origin, yaw, target):
        if not self.segment_length:
            return math.dist(origin[::2], target[::2])
        # HitDetection 7 extends the endpoint along the unit's yaw.
        # IsScope2D measures the distance to the finite segment.
        # MoveForDegree stores the angle and endpoint as floats. At map
        # coordinates, rounding the endpoint can change a boundary hit.
        angle = as_f32((270 - yaw - self.rotation) * 6.283185005187988 / 360)
        x, z = map(as_f32, origin[::2])
        tx, tz = map(as_f32, target[::2])
        end_x = as_f32(x + as_f32(math.cos(angle)) * self.segment_length)
        end_z = as_f32(z + as_f32(math.sin(angle)) * self.segment_length)
        dx, dz = as_f32(end_x - x), as_f32(end_z - z)
        squared = as_f32(dx * dx + dz * dz)
        projection = as_f32((tx - x) * dx + (tz - z) * dz)
        if squared >= as_f32(1e-9) and projection >= 0:
            if projection > squared:
                x, z = end_x, end_z
            else:
                t = as_f32(projection / squared)
                x, z = as_f32(x + t * dx), as_f32(z + t * dz)
        return as_f32(math.hypot(tx - x, tz - z))

    @property
    def spatial_probe(self):
        return self.trigger[2] == "10001" and self.trigger[4] in ("1", "7")

    @property
    def scene_players(self):
        return self.trigger[2] == "10001" and self.trigger[4] == "5"

    @property
    def locked(self):
        return not self.non_contact and self.trigger[4] in ("0", "2")

    @property
    def non_contact(self):
        return (self.projectile is not None or self.dispel is not None or self.dismiss is not None or self.heal_percent > 0
                or self.release_grapple or self.heal_amount > 0 or self.target_rage > 0
                or self.target_marker is not None or self.target_stack is not None
                or self.summon is not None or self.search is not None or self.scene_spawn is not None
                or self.retire_source or self.countdown is not None
                or self.self_state is not None or self.threat_delta is not None
                or self.unit is not None or self.line is not None or self.trigger[2] in ("10007", "20026"))


@dataclass(frozen=True, slots=True)
class GroundLine:
    """10010 projects from the caster, the method destination or the current target."""
    distance: float
    anchor: int
    rotation: int = 0
    spread: int = 0
    at_end: bool = False
    keep_facing: bool = False

    def heading(self, yaw, seed):
        # Trigger resets RandF from the cast seed for every spread event.
        offset = method_random(seed) % (2 * self.spread) - self.spread if self.spread else 0
        return (yaw + self.rotation + offset) % 360

    @classmethod
    def read(cls, event, metres_per_yard, *, at_end=False, scheduled=False, saved_aim=False):
        phase, frame, anchor, rotation, spread, yards = (parse_int(event[i] or "0") for i in (1, 3, 4, 5, 6, 7))
        reset = scheduled and not (rotation or spread) and event[8:9] == ("1",)
        if (phase != (4 if at_end else 0) or anchor not in ((0, 1, 2, 3) if saved_aim else (0, 2, 3))
                or (at_end and (anchor != 3 or rotation or spread or not yards))
                or (frame and not scheduled) or spread < 0 or yards < 0 or (not yards and not anchor and not reset)
                or (len(event) > 8 and event[8] not in ("", "0", "1"))
                or any(v not in ("", "0") for v in event[9:])):
            raise ValueError(f"unsupported ground line: {event[0]}")
        return cls(yards * metres_per_yard, anchor, rotation, spread, at_end, len(event) > 8 and event[8] == "1")


@dataclass(frozen=True, slots=True)
class SkillTravel:
    mode: int
    stop: float
    speed: float
    frame: int = 0

    @classmethod
    def read(cls, trigger, frames):
        frame, mode, stop, speed = (parse_int(v or "0") for v in trigger[3:7])
        if (trigger[1] not in ("", "0") or not 0 <= frame <= frames or mode not in (1, 3, 4, 8)
                or stop < 0 or speed <= 0
                or any(v not in ("", "0") and not (mode == 3 and i == 8 and v == "1")
                       for i, v in enumerate(trigger[7:], 7))):
            raise ValueError(f"unsupported skill movement: {trigger[0]}")
        return cls(mode, stop / 1000, speed / 1000, frame)


@dataclass(frozen=True, slots=True)
class HitState:
    """One of the four method state slots resolved after the hit reaction."""
    group: int
    chance: int
    seconds: int
    attributes: AttributeStack | None = None
    instant: VitalLoss | None = None
    reduction: CountdownReduction | None = None

    @property
    def controls(self):
        if self.instant or self.reduction:
            return False
        return self.attributes is None or bool(self.attributes.first.loss and self.attributes.first.loss.control)

    @property
    def changes_limits(self):
        if not self.attributes:
            return False
        return any((1, index) in effect.modifiers
                   for effect in (self.attributes.first, *self.attributes.transitions.values())
                   for index in (1, 2, 3))

    def applies(self, draw):
        # BeHit initializes the sample to zero and only draws for positive
        # thresholds. The comparison is inclusive, even at threshold zero.
        sample = draw(100) if self.chance > 0 else 0
        return sample <= self.chance

    @classmethod
    def collision(cls, manager, event):
        # 20024 dispatches directly to the state manager. A zero threshold
        # uses the guaranteed, no-draw path in applies().
        state = cls.read(manager, parse_int(event[5]), 0, 0)
        seconds = parse_int(event[6] or "0")
        if seconds and seconds != state.seconds:
            raise ValueError(f"unsupported collision duration: {event[0]}")
        return state

    @classmethod
    def read(cls, manager, group, chance, source):
        if group <= 0 or source:
            raise ValueError(f"unsupported state recipient or reference: {group}/{source}")
        family = manager.table(205).row(group).cells
        data = timed_hit_child(manager, family)
        seconds = parse_int(data[2] or "0")
        if (seconds == -2 and family[4] == "-1" and family[17] not in ("", "0", "*")
                and 0 <= chance <= 100):
            return cls(group, chance, seconds, reduction=CountdownReduction.read(manager, family, data))
        # 18185 modifies fight attribute 25 (rage coefficient), not the
        # current rage column 15. Its two-second layer is not an instant debit.
        if (seconds > 0 and data[8].startswith('0*25*') and data[12] == '1'
                and parse_int(data[13] or '0') < 0):
            raise ValueError(f'unsupported timed rage coefficient and percent loss: {group}/{data[1]}')
        # Category 5 still checks state resistance, but a -2 child
        # triggers immediately. Column 21 suppresses persistence only.
        instant_health = (family[4] == "5" and data[12] == "1" and data[14] in ("", "0")
                          and all(v in ("", "0", "1", "*") for v in family[21:23]))
        # Non-persistent HP debits can still carry an icon. Neither the
        # presentation key nor the no-save bit turns an immediate child
        # into a timed modifier. Keep all script and successor checks.
        transient_hp = (seconds == -2 and family[4] == "-1" and tuple(family[21:23]) == ("1", "1")
                        and data[14] in ("", "0") and parse_int(data[13] or "0") < 0)
        flags = family[5:21] if instant_health else family[5:22]
        if transient_hp:
            flags = (*family[5:9], *family[10:21])
        if (seconds == -2 and 0 <= chance <= 100 and (family[4] == "-1" or instant_health)
                and data[12] in ("", "0", "1")
                and all(v in ("", "0", "*") for v in (*flags, *family[23:], *data[3:5],
                                                        *data[8:12], *data[15:]))):
            life, mana = (-parse_int(v or "0") for v in data[13:15])
            if min(life, mana) != 0 or max(life, mana) <= 0 or (mana and chance != 100):
                raise ValueError(f"unsupported instant state payload: {group}")
            loss = VitalLoss(0, life, mana, 0, data[12] == "1", False)
            return cls(group, chance, seconds, instant=loss)
        periodic = parse_int(data[10] or "0") > 0
        if family[16] not in ("", "0", "*") and (periodic or family[4] == "-1"):
            end = parse_int(family[16])
            successor = manager.table(205).row(end).cells
            if periodic and family[4] == successor[4] == "3":
                stack = AttributeStack.read(manager, group, periodic=True, timed_end=True)
                return cls(group, chance, seconds, stack)
            # Other chains must end in one terminal control.
            if successor[16] not in ("", "0", "*") or successor[4] != "1":
                raise ValueError(f"unsupported control successor {group}/{end}")
            control = cls.read(manager, end, 100, 0)
            if control.attributes or not control.controls:
                raise ValueError(f"unsupported expiry control {end}")
            stack = AttributeStack.read(manager, group, periodic=periodic, end_control=(end, control.seconds))
            return cls(group, chance, seconds, stack)
        if periodic:
            return cls(group, chance, seconds, AttributeStack.read(manager, group, periodic=True))
        if data[3] in ("", "0", "1454") or data[8].startswith("1*28*-"):
            return cls(group, chance, seconds, AttributeStack.read(manager, group, timed_end=True))
        # Full control with a single positive timer. Do not silently drop
        # attribute changes, periodic damage or stacking transitions.
        if (seconds <= 0 or not parse_int(data[3] or "0")
                or any(v not in ("", "0", "*") for v in (*family[13:18], *data[8:18], *data[19:]))):
            raise ValueError(f"unsupported hit state: {group}")
        base = manager.table(203).row(parse_int(data[3])).cells
        if (int(base[2] or 0) or int(base[3] or 0)) and not any(v not in ("", "0") for v in base[4:]):
            return cls(group, chance, seconds, AttributeStack.read(manager, group, timed_end=True))
        if len(base) > 36 and (int(base[36] or 0) or int(base[22] or 0) or base[17] == "-1"):
            return cls(group, chance, seconds, AttributeStack.read(manager, group, timed_end=True))
        if (len(base) > 24 and parse_int(base[7] or "0") and parse_int(base[24] or "0") > 0
                and all(v in ("", "0") for i, v in enumerate(base) if i >= 4 and i not in (7, 24))):
            return cls(group, chance, seconds)
        if (not parse_int(base[7] or "0") or not parse_int(base[8] or "0")
                or any(v not in ("", "0") for i, v in enumerate(base)
                       if i >= 4 and i not in (6, 7, 8, 9, 28, 31))):
            raise ValueError(f"unsupported hit traits: {group}")
        return cls(group, chance, seconds)


@dataclass(frozen=True, slots=True)
class HitControl:
    """A guaranteed victim state followed by optional relocation, without damage."""
    group: int
    seconds: int
    shift: TargetShift | None

    @classmethod
    def read(cls, manager, method):
        state, = method.triggers(20024)
        contact, = method.triggers(10001)
        row = method.row
        if (state[1] != "2" or state[4] != "2" or state[5] != row[19] or row[20] != "100"
                or any(v not in ("", "0") for v in (*row[16:19], *row[21:], state[3], *state[6:]))
                or contact[1] not in ("", "0") or contact[4] != "0"
                or row[11:13] != ("1", "1")):
            raise ValueError(f"unsupported state contact: {method.key}")
        group = parse_int(state[5])
        child, = typed_value(manager.table(205).row(group).cells[3], 4)
        data = manager.table(204).row(child).cells
        seconds = parse_int(data[2] or "0")
        if seconds <= 0 or not int(data[3] or 0) or any(v not in ("", "0", "*") for v in data[8:]):
            raise ValueError(f"unsupported control state: {group}")
        base = manager.table(203).row(parse_int(data[3])).cells
        if not int(base[7] or 0) or not int(base[8] or 0):
            raise ValueError(f"not a full control state: {group}")
        shift = method.target_shift()
        if method.triggers(20026):
            transfer, = method.triggers(20026)
            if (not shift or shift.mode != "source" or method.events.index(transfer) < method.events.index(state)
                    or any(v not in ("", "0") for v in (transfer[3], *transfer[6:]))):
                raise ValueError(f"unsupported control transfer: {method.key}")
        return cls(group, seconds, shift)


@dataclass(frozen=True, slots=True)
class AreaAction:
    """Timed contacts with optional travel and passive visual units."""
    skill: int
    slot: int
    method: SkillMethod
    timing: SkillTiming
    events: tuple[AreaEvent, ...]
    reach: float
    limit: int
    flags: int
    repeats: int
    travel: SkillTravel | None = None
    line: GroundLine | None = None
    control: HitControl | None = None
    flight: FlightSpec | None = None
    bound_to_method: bool = False
    pursuit: PursuitSpec | None = None
    nearby: bool = False
    self_target: bool = False
    on_break: tuple[StateDispel, ...] = ()
    vanish_on_death: bool = True

    @property
    def positioning(self):
        return all(e.line is not None or e.trigger[2] == "10007" or
                   (not self.limit and (e.self_state or e.dispel)) for e in self.events)

    @property
    def grapple(self):
        return self.events[0].grapple if self.events else None

    @property
    def checks_segment(self):
        return any(e.segment_length for e in self.events)

    @property
    def transfers_destination(self):
        return any(e.trigger[2] == "20026" and e.trigger[4] == "1" for e in self.events)

    @property
    def orders_timers(self):
        # Apply ground contacts before expiring their states, even when
        # one poll spans both a launch and the entire state lifetime.
        return (self.nearby and any(v not in ("", "0") for v in self.method.row[19:31:3])
                or any(e.after_hit or e.collision_state for e in self.events))

    @property
    def launches_fields(self):
        return any(e.child is not None for e in self.events)

    def start(self, at, *, interval=0, locked=None):
        if any(e.locked or e.projectile for e in self.events) and locked is None:
            raise ValueError("targeted checks require the original victim")
        return AreaCast(self, self.timing.start(at, interval=interval), locked)


@dataclass(frozen=True, slots=True)
class MovementObservation:
    scene_epoch: int
    actor: int
    generation: int
    at: float
    position: tuple
    yaw: float
    flying: bool

    def __post_init__(self):
        if not isinstance(self.flying, bool) or not math.isfinite(self.at):
            raise ValueError('invalid movement observation')
        object.__setattr__(self, 'position', tuple(self.position))
        if len(self.position) != 3 or not all(math.isfinite(v) for v in (*self.position, self.yaw)):
            raise ValueError('invalid movement coordinates')


class ProbeHistory:
    """Bounded per-actor samples. Retire the history with its scene instance."""
    def __init__(self, scene_epoch, capacity):
        if capacity < 1:
            raise ValueError('invalid history capacity')
        self.scene_epoch = scene_epoch
        self.capacity = capacity
        self.actors = {}
        self.retired = {}

    def retire(self, scene_epoch, actor, generation):
        """Drop snapshots at scene exit; stale removal must not evict a replacement."""
        if scene_epoch != self.scene_epoch:
            return False
        samples = self.actors.get(actor)
        if not samples or samples[next(reversed(samples))].generation != generation:
            return False
        del self.actors[actor]
        self.retired[actor] = generation
        return True

    def record(self, observation):
        if observation.scene_epoch != self.scene_epoch:
            raise ValueError('wrong movement scene')
        retired = self.retired.get(observation.actor)
        if retired is not None and observation.generation <= retired:
            raise ValueError('retired movement observation')
        samples = self.actors.setdefault(observation.actor, {})
        if samples:
            last = samples[next(reversed(samples))]
            if observation.generation < last.generation or observation.at < last.at:
                raise ValueError('stale movement observation')
            if observation.generation != last.generation:
                samples.clear()
        samples[observation.at] = observation
        if len(samples) > self.capacity:
            del samples[next(iter(samples))]

    def read(self, scene_epoch, actor, generation, due):
        sample = self.actors.get(actor, {}).get(due)
        if scene_epoch != self.scene_epoch or sample is None or sample.generation != generation:
            raise ValueError('missing exact movement observation')
        return sample


@dataclass(frozen=True, slots=True)
class SpatialSample:
    """One synchronized 3D probe, including the source facing before event rotation."""
    origin: tuple
    target: tuple
    yaw: float

    def __post_init__(self):
        if (len(self.origin) != 3 or len(self.target) != 3
                or not all(math.isfinite(v) for v in (*self.origin, *self.target, self.yaw))):
            raise ValueError('invalid spatial sample')


@dataclass(frozen=True, slots=True)
class ScopePose:
    """Movement observations for one eligible pair at the probe timestamp."""
    source_flying: bool
    target_flying: bool
    metres_per_yard: float
    pitch: float
    segment_end: tuple | None
    centres_coincide: bool
    inner_radius: float = 0
    spatial: SpatialSample | None = None

    @classmethod
    def from_history(cls, history, scene_epoch, source, target, due, *, metres_per_yard,
                     pitch, segment_end, centres_coincide, inner_radius=0):
        start = history.read(scene_epoch, *source, due)
        end = history.read(scene_epoch, *target, due)
        return cls(start.flying, end.flying, metres_per_yard, pitch, segment_end, centres_coincide,
                   inner_radius, SpatialSample(start.position, end.position, start.yaw))

    def __post_init__(self):
        if not all(isinstance(v, bool) for v in (self.source_flying, self.target_flying, self.centres_coincide)):
            raise ValueError('missing scope movement observation')
        if not math.isfinite(self.metres_per_yard) or self.metres_per_yard <= 0:
            raise ValueError('invalid scope scale')


@dataclass(slots=True)
class AreaCast:
    action: AreaAction
    times: CastTimes
    locked: tuple | None
    destination: tuple | None = None
    counts: dict = field(default_factory=dict)
    cursor: int = 0
    pending: list | None = None
    last_contact: tuple | None = None
    pending_ids: dict = field(default_factory=dict, init=False)
    locked_auto_id: int | None = None

    def _targets(self, event, candidates, origin, yaw, caster_size, in_range, count_successes,
                 scope_filter=None, due=None, scope_at=None):
        # GetMayHit limits distinct objects and hits per object independently.
        eligible = []
        spatial = []
        mixed = scope_at is not None and event.trigger[2] == '10001' and event.trigger[4] == '1'
        locked = self.locked if event.locked else None
        for key, obj in candidates.items():
            lock = key, obj.generation
            if locked is not None and (locked != lock or (
                    self.locked_auto_id is not None and obj.auto_id != self.locked_auto_id)):
                continue
            count = self.counts.get(lock, 0)
            if count >= self.action.repeats or not count and len(self.counts) >= self.action.limit:
                continue
            if scope_filter is not None and not scope_filter(event, due, obj):
                continue
            if mixed:
                if obj.health <= 0:
                    continue
                pose = scope_at(event, due, obj)
                if pose.source_flying or pose.target_flying:
                    sample = pose.spatial
                    if in_scope_3d(sample.origin if sample else origin, sample.target if sample else obj.position,
                                   yaw=(sample.yaw if sample else yaw) + event.rotation, pitch=pose.pitch,
                                   radius=event.radius, half_angle=event.arc, caster_size=caster_size,
                                   target_size=obj.size, segment_end=pose.segment_end,
                                   centres_coincide=pose.centres_coincide, inner_radius=pose.inner_radius,
                                   half_height=scope_vertical_limit(event.trigger, pose.metres_per_yard)):
                        spatial.append(lock)
                    continue
            eligible.append((key, obj))
        if event.scene_players:
            # CScnObjMngS walks its player map by AutoID. Freeze the
            # whole order; a rejected BeHit must leave room for later IDs.
            return [(key, obj.generation) for key, obj in sorted(eligible, key=lambda item: item[1].auto_id)]
        half_angle = event.arc
        if event.segment_length:
            # Use the segment's own angle and source-overlap test.
            half_angle = 180
            eligible = [(k, obj) for k, obj in eligible if event.covers_segment(
                origin, yaw, obj.position, caster_size, obj.size)]
            if in_range is None:
                in_range = lambda obj, radius: True  # Already checked the finite segment.
        ordered = select_targets(eligible, origin, radius=event.radius, caster_size=caster_size,
                                 yaw=yaw + event.rotation, half_angle=half_angle, in_range=in_range,
                                 allow_overlap=True, by_id=True)
        if spatial:
            ordered.extend(spatial)
            ordered.sort(key=lambda lock: (getattr(candidates[lock[0]], 'auto_id', lock[0]), lock))
        if count_successes:
            # GetMayHit checks the distinct-object cap against the hits
            # already accepted. A rejected BeHit leaves the next object eligible.
            return ordered
        result = []
        free = self.action.limit - len(self.counts)
        for lock in ordered:
            if lock not in self.counts:
                if not free:
                    continue
                free -= 1
            result.append(lock)
        return result

    def advance(self, now, origin, yaw, candidates, accept, *, caster_size=0, in_range=None,
                pose_at=None, single_event=False, count_successes=False, pause_after=None, scope_filter=None,
                scope_at=None):
        """Freeze recipients per frame event. Retry only uncommitted recipients.

        candidates maps the currently eligible hostile ids to world objects.
        accept(index, scheduled_at, event, lock) gets lock=None for non-contact events.
        False defers a contact. For scene or count_successes probes None skips
        a rejected recipient without consuming a hit or changing the frozen order.
        pose_at reads both position and facing after earlier events, including same-frame aim.
        scope_at(event, due, target) supplies ScopePose for type 1, after scene filtering.
        scope_filter(event, due, target) checks scope eligibility before target limits.
        Like pose_at it is evaluated at initial selection, not on delivery retries.
        single_event lets detached units rescan for a different same-frame probe.
        pause_after suspends the current probe only after a committed hit on
        that exact lock. A nested exit probe may run before the remaining targets.
        The caller owns the damage roll and returns False on backpressure.
        """
        for index, due in self.times.due(now, self.cursor):
            event = self.action.events[index]
            if event.non_contact:
                if not accept(index, due, event, None):
                    return False
            else:
                if self.pending is None:
                    point, facing = pose_at(due) if pose_at is not None else (origin, yaw)
                    targets = self._targets(event, candidates, point, facing, caster_size, in_range, count_successes,
                                            scope_filter, due, scope_at)
                    # Session keys survive a leave/rejoin; scene AutoIDs do not.
                    self.pending_ids = {key: getattr(candidates[key], 'auto_id', None) for key, _ in targets}
                    self.pending = targets[::-1]
                while self.pending:
                    lock = self.pending[-1]
                    obj = candidates.get(lock[0])
                    if (obj is not None and obj.health > 0 and obj.generation == lock[1]
                            and getattr(obj, 'auto_id', None) == self.pending_ids.get(lock[0])):
                        # A nested phase-4 probe may already have spent this
                        # recipient's quota since the candidate list was frozen.
                        count = self.counts.get(lock, 0)
                        if count >= self.action.repeats or not count and len(self.counts) >= self.action.limit:
                            self.pending.pop()
                            continue
                        result = accept(index, due, event, lock)
                        if result is None and (count_successes or event.scene_players):
                            self.pending.pop()
                            continue
                        if not result:
                            return False
                        self.counts[lock] = self.counts.get(lock, 0) + 1
                        if lock == pause_after:
                            self.pending.pop()
                            return False
                    self.pending.pop()
                self.pending = None
                self.pending_ids.clear()
            self.cursor += 1
            if single_event:
                break
        return self.cursor == len(self.action.events)


@dataclass(frozen=True, slots=True)
class ProjectileStage:
    action: ProjectileAction
    times: CastTimes


def _stage_times(action, epoch, offset):
    """Resolve once from the skill epoch. Adding two float durations can delay a hit by one poll."""
    step = LOGIC_STEP_MS / 1000
    releases = tuple(epoch + (offset + round(t / step)) * step for t in action.timing.releases)
    return CastTimes(epoch + offset * step, releases, epoch + (offset + action.method.frames) * step)


@dataclass(frozen=True, slots=True)
class SkillSequence:
    """An ordered method group without conditional jumps."""
    skill: int
    reach: float
    frames: int
    flags: int
    stages: tuple[tuple[int, AreaAction | ProjectileAction], ...]
    slot: int = 0
    self_target: bool = False
    entry_method: SkillMethod | None = None
    orders_timers: bool = False

    def start(self, at, *, locked, interval=0):
        if locked is None and any(isinstance(action, ProjectileAction) or any(e.locked or e.projectile for e in action.events)
                                  for _, action in self.stages):
            raise ValueError("targeted checks require the original victim")
        step = LOGIC_STEP_MS / 1000
        casts = []
        for offset, action in self.stages:
            times = _stage_times(action, at, offset)
            casts.append(ProjectileStage(action, times) if isinstance(action, ProjectileAction)
                         else AreaCast(action, times, locked))
        return SequenceCast(tuple(casts), at + max(interval, self.frames * step), locked, self_target=self.self_target)


@dataclass(slots=True)
class SequenceCast:
    stages: tuple[AreaCast | ProjectileStage, ...]
    ready_at: float
    locked: tuple
    cursor: int = 0
    self_target: bool = False


@dataclass(frozen=True, slots=True)
class MethodJump:
    condition: int
    value: int
    destination: int
    groups: frozenset[int]
    chance: int

    @classmethod
    def read(cls, manager, definition, slot, event, *, natural=False, decision_frame=0):
        phase, frame, kind, value, cross, method = (parse_int(v or "0") for v in event[1:2] + event[3:8])
        chance = parse_int(event[8] or "0") if len(event) > 8 else 0
        if (phase not in ((3, 4) if natural else (0, 4)) or frame != decision_frame or cross
                or kind not in (0, 1, 2, 5, 6, 7, 8, 9, 10) or kind == 7 and (natural or value < 0)
                or kind == 8 and (natural or value < 0)
                or chance and kind not in (1, 2, 5, 9, 10)
                or any(v not in ("", "0") for v in event[9:])):
            raise ValueError(f"unsupported method jump: {event[0]}")
        destination = definition.slot(method) if method else len(definition.methods)
        if destination <= slot:
            raise ValueError(f"cyclic method jump: {event[0]}")
        groups = frozenset()
        if kind in (1, 2, 9, 10):
            if value <= 0:
                raise ValueError(f"invalid state branch: {event[0]}")
            if value > 100000:
                binding = manager.table(208).row(value - 100000).cells[2]
                groups = frozenset(typed_value(binding, 4))
            else:
                groups = frozenset((value,))
        return cls(kind, value, destination, groups, chance)

    def matches(self, at, source, target, down, seed, *, within=None, lucky_rate=0):
        if self.condition in (1, 2, 9, 10):
            states = source if self.condition <= 2 else target
            present = any(g in self.groups and end > at for g, (_, end) in states.items())
            if present != (self.condition in (1, 9)):
                return False
        elif self.condition == 5 and not down:
            return False
        elif self.condition == 6:
            return method_random(seed) % 100 < self.value
        elif self.condition == 8:
            # Jump calls GetMaxRand(10000) after SRandF. The lucky rate is
            # attribute 51 in ten-thousandths, separate from critical chance.
            threshold = (10000 + lucky_rate) * self.value // 100
            return method_random(seed) % 10000 < threshold
        elif self.condition == 7:
            if within is None:
                raise ValueError("distance branch needs the current target")
            return within(self.value)
        return self.chance <= 0 or method_random(seed) % 100 < self.chance


def first_packet_seed(entry, previous, fresh):
    """A failed frame-zero probability test has just reseeded RandF and drawn once."""
    if any(jump.condition in (6, 8) for jump in entry):
        return method_random(method_random(previous))
    return fresh


@dataclass(frozen=True, slots=True)
class BranchStep:
    method: SkillMethod
    contact: AreaAction | None
    entry: tuple[MethodJump, ...]
    exit: tuple[MethodJump, ...]
    # A selector with only fixed jumps can exit early on success. On
    # failure it must still consume the rest of its original duration.
    decision_frame: int = 0
    successor: ContactAction | SkillSequence | None = None
    exit_dispels: tuple[StateDispel, ...] = ()
    exit_links: tuple[tuple[MethodJump, ContactAction | SkillSequence], ...] = ()


@dataclass(frozen=True, slots=True)
class BranchAction:
    skill: int
    reach: float
    steps: tuple[BranchStep, ...]
    self_target: bool = False
    ground_target: bool = False


@dataclass(slots=True)
class BranchCast:
    """Advance only at actual method boundaries. Frozen contacts own their retries."""
    action: BranchAction
    locked: tuple
    seed: int
    start: float
    cursor: int = 0
    elapsed: int = 0
    ending: bool = False
    announced: bool = False
    fresh_seed: int = 0
    target_id: int | None = None

    @property
    def at(self):
        return self.start + self.elapsed * (LOGIC_STEP_MS / 1000)

    def start_contact(self, action, offset):
        return AreaCast(action, _stage_times(action, self.start, offset), self.locked)

    def transition(self, source, target, down, *, within=None, lucky_rate=0):
        """Return a method only on entry. A terminal jump has no successor."""
        step = self.action.steps[self.cursor]
        for jump in step.exit if self.ending else step.entry:
            if jump.matches(self.at, source, target, down, self.seed, within=within, lucky_rate=lucky_rate):
                # Create consumes this frame's TaskLogic call even when
                # its frame-zero trigger skips the method before the packet.
                if not self.ending and jump.destination < len(self.action.steps):
                    self.elapsed += 1
                self.cursor = jump.destination
                self.ending = False
                return None
        if self.ending:
            if step.decision_frame:
                self.elapsed += step.method.frames - step.decision_frame
            self.cursor += 1
            self.ending = False
            return None
        if not self.announced:
            self.seed = first_packet_seed(step.entry, self.seed, self.fresh_seed)
        self.elapsed += step.decision_frame or max(1, step.method.frames)
        self.ending = True
        return step


@dataclass(frozen=True, slots=True)
class SkillDefinition:
    table: int
    key: int
    group: tuple
    methods: tuple[SkillMethod, ...]

    @classmethod
    def read(cls, manager, table, key):
        if table not in GROUP_TABLES:
            raise ValueError(f"not a skill group table: {table}")
        group = manager.table(table).row(key).cells
        methods = []
        mask = parse_int(group[6] or "0") if len(group) > 6 else 0x48
        mode = parse_int(group[23] or "0") if len(group) > 23 else 0
        positioning = True
        if mode == 1 and table in (196, 214, 217, 220, 1362, 1365):
            positioning = bool(parse_int(group[5] or "0") & 2)
        for method_id in typed_value(group[2], 4) if group[2] else ():
            row = manager.table(table + 1).row(method_id).cells
            ids = typed_value(row[2], 4) if row[2] else ()
            events = tuple(manager.table(table + 2).row(i).cells for i in ids)
            methods.append(SkillMethod(method_id, row, events, mask, mode, npc_positioning=positioning))
        return cls(table, key, group, tuple(methods))

    def resolve_slot(self, slot):
        if slot is None:
            if len(self.methods) != 1:
                raise ValueError(f"method selection required: {self.table}/{self.key}")
            slot = 0
        if not 0 <= slot < len(self.methods):
            raise ValueError(f"invalid method slot: {slot}")
        return slot

    def contact(self, metres_per_yard, *, slot=None):
        """Resolve a single-target contact after the source has selected its branch."""
        slot = self.resolve_slot(slot)
        method = self.methods[slot]
        event = method.direct_hit()
        # A type 0/2 probe only inspects the locked target, even if the
        # method's maximum distinct targets is greater than one.
        if parse_int(method.row[11] or "0") <= 0 or any((v or "0") != "0" for v in event[8:]):
            raise ValueError(f"unsupported contact geometry: {method.key}")
        reach, radius = (parse_int(v or "0") for v in (method.row[10], event[5]))
        arc = _hit_arc(event)
        if metres_per_yard <= 0 or min(reach, radius, arc) < 0:
            raise ValueError(f"invalid contact distances: {method.key}")
        return ContactAction(self.key, slot, method, method.contact_timing(),
                             reach * metres_per_yard, radius * metres_per_yard, arc,
                             parse_int(method.row[8] or "0"), _hit_rotation(event))

    def slot(self, method_id):
        for i, method in enumerate(self.methods):
            if method.key == method_id:
                return i
        raise ValueError(f"unknown method {method_id} for skill {self.table}/{self.key}")

    def status_jump(self, source, target_status):
        """CMethodBase::Jump case 5 queries status 1 on the effective target.

        Return only an explicit jump. The caller controls ordinary progression.
        Conditional probability and other jump kinds need their own evaluation.
        """
        jumps = self.methods[source].triggers(10006)
        if (len(jumps) != 1 or jumps[0][4] != "5" or jumps[0][6] not in ("", "0")
                or (len(jumps[0]) > 8 and jumps[0][8] not in ("", "0"))):
            raise ValueError(f"unsupported status branch: {self.table}/{self.key}/{source}")
        return self.slot(parse_int(jumps[0][7])) if 1 in target_status else None


class UnsupportedDirectHit(ValueError):
    def __init__(self, method, server):
        super().__init__(f'not a single direct hit method: {method.key}')
        self.method = method
        self.server = server


class UnsupportedAreaEvent(ValueError):
    """Keep the actual nested method and row across attack-pool wrapping."""

    def __init__(self, method, trigger):
        super().__init__(f"unsupported area trigger: {trigger[0]}")
        self.method_key = method.key
        self.method = method
        self.trigger = trigger


class SkillCatalog:
    """One lazy definition cache per world. Ordinals are local to their table family."""

    # Keep ground scope experiments separate from flight and collision probes.
    _area_terrain = staticmethod(_terrain_bypass)

    def __init__(self, manager, *, shadow=False):
        self.manager = manager
        self.shadow = shadow
        self._definitions = {}
        self._hit_states = {}

    def with_definition(self, definition):
        """Isolate an already-consumed event without rewriting the world's cached methods."""
        catalog = SkillCatalog(self.manager, shadow=self.shadow)
        catalog._definitions[definition.table, definition.key] = definition
        return catalog

    def hit_states(self, method):
        slots = tuple(method.row[19:31])
        if slots not in self._hit_states:
            states = []
            for offset in range(0, 12, 3):
                group, chance, source = (parse_int(v or "0") for v in slots[offset:offset + 3])
                if group or chance or source:
                    try:
                        states.append(HitState.read(self.manager, group, chance, source))
                    except KeyError as error:
                        raise ValueError(f"missing state data for {method.key}/{group}") from error
            # A preceding timed mark is installed before the final loss.
            # Do not reorder further slots around a potentially lethal hit.
            if len(states) > 1 and any(s.reduction for s in states):
                raise ValueError(f"mixed area timer callback: {method.key}")
            if len(states) > 1 and any(s.instant for s in states):
                if (not states[-1].instant or not states[-1].instant.health
                        or any(not s.attributes or s.attributes.first.modifiers or s.attributes.first.loss
                               or s.attributes.transitions or s.attributes.end_control or s.attributes.expiry
                               for s in states[:-1])):
                    raise ValueError(f"mixed instantaneous and timed states: {method.key}")
            self._hit_states[slots] = tuple(states)
        return self._hit_states[slots]

    def server_release(self, table, skill, metres_per_yard, *, slot=None):
        """20018 dispatches 10002. Only a child 20017 computes a delayed point hit."""
        definition = self[table, skill]
        slot = definition.resolve_slot(slot)
        method = definition.methods[slot]
        releases = method.triggers(20018)
        for event in releases:
            unit, bank = method_unit(self.manager, parse_int(event[4]))
            if not unit[2]:
                raise ValueError(f"empty server unit: {unit[1]}")
            if any(self.manager.table(bank).row(k).cells[2] == "20017" for k in typed_value(unit[2], 4)):
                if method.target_mode != 1:
                    raise ValueError(f"unsupported delayed target: {method.key}")
                # A later projected unit is independent of the delayed lock.
                # Keep both on the method timeline, including intervening 10010.
                if (method.triggers(10001) or len(releases) > 1
                        or method.triggers(10010) and method.triggers(10002)):
                    return self._area(definition, slot, metres_per_yard, allow_locked=True, npc_control=True)
                for sibling in method.events:
                    if sibling is event or 30000 <= parse_int(sibling[2]) < 40000:
                        continue
                    if sibling[1:3] == ("0", "20013") and 0 <= parse_int(sibling[3] or "0") <= method.frames:
                        continue  # Player-only talisman gain.
                    if sibling[1] == "2" and sibling[2] in ("20008", "20024"):
                        # The sole hit belongs to the 20017 unit. Its phase-2
                        # list is independent of the launcher's collision list.
                        continue
                    raise ValueError(f"unsupported delayed sibling: {sibling[0]}")
                return ProjectileAction.from_release(self.manager, skill, slot, method, metres_per_yard, event)
        return self.fields(table, skill, metres_per_yard, slot=slot, npc_control=True)

    def projectile(self, table, skill, metres_per_yard, *, slot=None):
        definition = self[table, skill]
        slot = definition.resolve_slot(slot)
        method = definition.methods[slot]
        return ProjectileAction.read(self.manager, skill, slot, method, metres_per_yard)

    def _grapple(self, definition, metres_per_yard):
        """Compile a single contact jump, its miss exit and the release method."""
        start, finish = definition.methods

        def server(method):
            return [e for e in method.events if not 30000 <= parse_int(e[2]) < 40000]

        probe, hold, jump, miss, cancel = server(start)
        if (definition.group[23] != "1" or start.row[11:13] != ("1", "1")
                or any(v not in ("", "0") for v in (*start.row[16:], start.row[7]))
                or probe[1:3] != ("0", "10001") or probe[4] != "0"
                or parse_int(probe[3]) + 1 != start.frames
                or hold[1:4] != ("2", "10008", "0")
                or jump[1:8] != ("2", "10006", "0", "0", "0", "0", str(finish.key))
                or miss[1:3] != ("4", "10006") or cancel[1:3] != ("5", "10009")
                or any(v not in ("", "0") for v in (*jump[8:], *miss[3:], *cancel[3:]))):
            raise ValueError(f"unsupported hold branch {start.key}")
        # Trigger 10008 reads the animation IDs in reverse order. Negative
        # IDs also set flags with additional effects on release.
        scale, end, begin, length, extra = (parse_int(v or "0") for v in hold[4:9])
        group = parse_int(self.manager.table(23).row(7).cells[1])
        if (min(begin, end, group) <= 0 or max(begin, end, group) > 65535 or min(length, scale, extra) < 0
                or max(scale, extra) > 0xffffffff or any(v not in ("", "0") for v in hold[9:])
                or self.manager.table(205).row(group).cells[4] != "-1"):
            raise ValueError(f"unsupported hold parameters {hold[0]}")
        grip = Grapple(definition.slot(parse_int(jump[7])), length, group, begin, end, scale, extra)
        stripped = replace(start, events=(probe,))
        first = self._area(replace(definition, methods=(stripped, finish)), 0, metres_per_yard, allow_locked=True)
        first = replace(first, events=(replace(first.events[0], grapple=grip),))

        tail = server(finish)
        if len(tail) < 3:
            raise ValueError(f"incomplete hold release {finish.key}")
        out = tail.pop()
        if out[1:3] != ("4", "10009") or any(v not in ("", "0") for v in out[3:]):
            raise ValueError(f"missing hold cleanup {finish.key}")
        hate = 0
        if tail[-1][1:5] == ("2", "20008", "0", "1"):
            event = tail.pop()
            if any(v not in ("", "0") for v in (event[5], *event[7:])):
                raise ValueError(f"unsupported hold threat {finish.key}")
            hate = parse_int(event[6])
        if len(tail) not in (2, 3):
            raise ValueError(f"unsupported hold stages {finish.key}")
        impact = tail.pop()
        release = tail.pop()
        if (impact[1:3] != ("0", "10001") or impact[4] != "0" or release[1:3] != ("0", "10009")
                or any(v not in ("", "0") for v in release[4:])
                or not 0 <= parse_int(release[3]) <= parse_int(impact[3]) <= finish.frames):
            raise ValueError(f"unsupported release {finish.key}")
        timeline = []
        if tail:
            event, = tail
            if (event[1:3] != ("0", "20024") or event[4] != "0" or event[6] != "1"
                    or any(v not in ("", "0") for v in event[7:])):
                raise ValueError(f"unsupported hold effect {finish.key}")
            family = self.manager.table(205).row(parse_int(event[5])).cells
            child, = typed_value(family[3], 4)
            data = self.manager.table(204).row(child).cells
            hp = parse_int(data[13])
            if (family[4] != "-1" or hp <= 0 or data[2] != "-2"
                    or any(v not in ("", "0", "*") for v in (*family[13:18], *data[3:7], *data[8:13], *data[14:]))
                    or not 0 <= parse_int(event[3]) <= parse_int(release[3])):
                raise ValueError(f"unsupported hold recovery {finish.key}")
            timeline.append(AreaEvent(event, heal_amount=hp))
        last = self._area(replace(definition, methods=(start, replace(finish, events=(impact,)))),
                          1, metres_per_yard, allow_locked=True)
        timeline.extend((AreaEvent(release, release_grapple=True), replace(last.events[0], contact_threat=hate)))
        step = LOGIC_STEP_MS / 1000
        timing = SkillTiming(last.timing.duration, tuple(parse_int(e.trigger[3]) * step for e in timeline))
        last = replace(last, timing=timing, events=tuple(timeline))
        exit_jump = MethodJump.read(self.manager, definition, 0, miss)
        return BranchAction(definition.key, first.reach, (
            BranchStep(start, first, (), (exit_jump,)), BranchStep(finish, last, (), ())))

    @staticmethod
    def _decision_frame(method, jumps):
        frames = {parse_int(e[3] or "0") for e in jumps}
        if not frames or frames == {0}:
            return 0
        # Keep selectors with hit events or competing clocks out of this
        # path. Each comparison at one instant reads the same action seed.
        if (len(frames) != 1 or not 0 < min(frames) <= method.frames
                or any(e[1] not in ("", "0") for e in jumps)
                or any(e[2] != "10006" and not 30000 <= int(e[2]) < 40000 for e in method.events)):
            raise ValueError(f"unsupported timed selector: {method.key}")
        return min(frames)

    def branch_action(self, table, skill, metres_per_yard, *, countdown=None):
        """Validate every path, including unselected branches, before a cast can begin."""
        definition = self[table, skill]
        if len(definition.methods) == 2 and definition.methods[0].triggers(10008):
            return self._grapple(definition, metres_per_yard)
        steps = []
        for slot, method in enumerate(definition.methods):
            entry, exit_jumps = [], []
            jumps = method.triggers(10006)
            decision = self._decision_frame(method, jumps)
            for event in jumps:
                jump = MethodJump.read(self.manager, definition, slot, event, decision_frame=decision)
                (entry if not decision and event[1] in ("", "0") else exit_jumps).append(jump)
            if (not method.frames and len(entry) == 1 and entry[0].condition == 5
                    and entry[0].destination == slot + 1):
                # With no separate default edge this would run BOTH contact
                # methods even on a standing target. Require rider selection.
                raise ValueError(f"requires explicit rider method: {method.key}")
            # A frame-zero jump before a probe skips this whole method.
            # Reject competing earlier effects until their order is represented.
            if entry:
                pending = len(entry)
                for event in method.events:
                    if event[1] not in ("", "0") or parse_int(event[3] or "0") or int(event[2]) >= 30000:
                        continue
                    if event[2] == "10006":
                        pending -= 1
                    elif pending and event[2] != "20013":
                        raise ValueError(f"event before branch decision: {event[0]}")
            contact = None
            if method.triggers(10001) or method.triggers(20018):
                if method.frames <= 0:
                    raise ValueError(f"unsupported branching contact: {method.key}")
                contact = self._area(definition, slot, metres_per_yard, allow_locked=True,
                                     npc_control=True, checked_jumps=exit_jumps, countdown=countdown)
            elif countdown and method.triggers(20024):
                # The exit selector can enter one of several marker stages.
                # A marker is applied on its fixed trigger, never on entry.
                marker, = (e for e in method.events if int(e[2]) < 30000 and e[2] != "10006")
                frame = parse_int(marker[3] or "0")
                if marker[1] != "0" or not 0 <= frame <= method.frames:
                    raise ValueError(f"unsupported branch marker: {method.key}")
                event = self._ranked_marker(method, marker)
                tick = LOGIC_STEP_MS / 1000
                contact = AreaAction(skill, slot, method, SkillTiming(method.frames * tick, (frame * tick,)),
                                     (event,), 0, 0, parse_int(method.row[8]), 0)
            elif (method.triggers(10002) and method.frames > 0
                  and definition.group[23] == "1"):
                # The branch cursor owns its jumps. A detached field keeps its
                # own clock and recipients once this stage has launched it.
                jumps = {e: None for e in method.triggers(10006)}
                contact = self.fields(table, skill, metres_per_yard, slot=slot,
                                      npc_control=True, scripted=jumps)
            else:
                # A damage coefficient on a selector without a hit probe is inert.
                tail = method.row[33:]
                if not slot and entry and method.target_mode == 1:
                    method.stamina_cost(100)
                    tail = (*method.row[33:37], *method.row[38:])
                if (method.frames < 0 or any(v not in ("", "0") for v in (*method.row[16:31], *tail))
                        or any(e[2] != "10006" and not 30000 <= int(e[2]) < 40000 for e in method.events)):
                    raise ValueError(f"unsupported branch preparation: {method.key}")
            steps.append(BranchStep(method, contact, tuple(entry), tuple(exit_jumps), decision))
        reach = parse_int(steps[0].method.row[10] or "0") * metres_per_yard
        if reach < 0 or not any(step.contact for step in steps):
            raise ValueError(f"invalid branching skill: {table}/{skill}")
        return BranchAction(skill, reach, tuple(steps))

    @staticmethod
    def _remove_trait(event, groups):
        if (event[2:6] != ("20006", "0", "0", "0") or parse_int(event[6]) not in groups
                or any(v not in ("", "0") for v in event[7:])):
            raise ValueError(f"unsupported sequence cleanup {event[0]}")
        return StateDispel.compile(None, event, 0)

    def _ranked_marker(self, method, marker):
        group = parse_int(marker[5])
        family = self.manager.table(205).row(group).cells
        state = SelfState.initial(self.manager, group)
        if (marker[2] != "20024" or marker[4] != "0" or state != SelfState(group, math.inf, 0, 0)
                or family[4] != "19" or any(v not in ("", "0") for v in (*marker[6:], *method.row[13:]))):
            raise ValueError(f"unsupported ranked marker: {method.key}")
        rank = parse_int(family[6] or "0"), parse_int(family[7] or "0")
        return AreaEvent(marker, self_state=state, state_rank=rank)

    def _positioning(self, skill, slot, method, server, metres_per_yard, *, traits=None):
        """A movement or aim stage has no hit probe, even if the method carries damage coefficients."""
        if any(v not in ("", "0") for v in (*method.row[16:31], *method.row[35:])):
            raise ValueError(f"unsupported preparation effects: {method.key}")
        timeline = []
        travel = None
        on_break = ()
        if (traits is not None and not slot and len(server) == 2
                and server[0][1:5] == ("0", "20024", "0", "0")
                and all(v in ("", "0") for v in server[0][6:])
                and server[1][1:3] == ("5", "20006")):
            # Untimed resistance belongs to the whole sequence. Validate
            # every subsequent exit before allowing this stage to run.
            state = SelfState.read(self.manager, parse_int(server[0][5]))
            if state != SelfState(state.group, float("inf"), 0, 0):
                raise ValueError(f"unsupported sequence state {state.group}")
            traits.add(state.group)
            on_break = (self._remove_trait(server[1], traits),)
            timeline.append((0, AreaEvent(server[0], self_state=state)))
            server = ()
        for event in server:
            if (traits is not None and len(server) == 1 and event[1:5] == ("0", "20024", "0", "0")
                    and all(v in ("", "0") for v in event[7:])):
                state = SelfState.timed_traits(self.manager, parse_int(event[5]), parse_int(event[6]))
                traits.add(state.group)
                timeline.append((0, AreaEvent(event, self_state=state)))
            elif traits is not None and len(server) == 1 and event[1:3] == ("4", "20024"):
                timeline.append((method.frames, self._ranked_marker(method, event)))
            elif traits and len(server) == 1 and event[1:3] == ("4", "20006"):
                dispel = self._remove_trait(event, traits)
                timeline.append((method.frames, AreaEvent(event, dispel=dispel)))
            elif event[2] == "10010" and not travel:
                line = GroundLine.read(event, metres_per_yard, scheduled=True)
                at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                timeline.append((at, AreaEvent(event, line=line)))
            elif event[2] == "10007" and not travel and timeline:
                travel = SkillTravel.read(event, method.frames)
                if any(at > travel.frame for at, _ in timeline):
                    raise ValueError(f"movement before aim: {method.key}")
                timeline.append((travel.frame, AreaEvent(event)))
            else:
                raise ValueError(f"unsupported preparation event: {method.key}")
        timeline.sort(key=lambda pair: pair[0])
        step = LOGIC_STEP_MS / 1000
        timing = SkillTiming(method.frames * step, tuple(at * step for at, _ in timeline))
        return AreaAction(skill, slot, method, timing, tuple(event for _, event in timeline),
                          0, 0, parse_int(method.row[8] or "0"), 0, travel=travel, on_break=on_break)

    def _visual_attachment(self, method):
        events = [e for e in method.events if not 30000 <= parse_int(e[2]) < 40000]
        if (len(events) != 1 or events[0][1:4] != ("0", "10002", "0") or events[0][5:8] != ("0", "1", "1")
                or any(v not in ("", "0") for v in (*events[0][9:], *method.row[13:31], *method.row[35:]))):
            return False
        unit, _ = method_unit(self.manager, parse_int(events[0][4]))
        return (unit[2] in ("", "0") and unit[3] == "0" and unit[10] == unit[15] == "1"
                and unit[5] == events[0][8] and unit[7] and parse_int(unit[4]) > 0
                and all(v in ("", "0", "0.0") for v in (*unit[11:14], *unit[16:])))

    def sequence(self, table, skill, metres_per_yard, *, npc_control=False):
        """Compile the whole natural progression. Reject unhandled server events."""
        definition = self[table, skill]
        if len(definition.methods) < 2:
            raise ValueError("sequence requires multiple methods")
        reach = parse_int(definition.methods[0].row[10] or "0") * metres_per_yard
        stages = []
        offset = 0
        end_line = None
        traits = set() if npc_control else None
        for slot, method in enumerate(definition.methods):
            if method.frames <= 0:
                raise ValueError(f"invalid sequence duration: {method.key}")
            if method.triggers(20018) and not end_line:
                build = self.server_release if npc_control else self.projectile
                action = build(table, skill, metres_per_yard, slot=slot)
                stages.append((offset, action))
            elif (method.triggers(10002) and not method.triggers(10001)
                  and (npc_control or not method.triggers(10007)) and not end_line):
                if npc_control and self._visual_attachment(method):
                    # No server probe. The preparatory method still consumes
                    # its duration before the next unit can be created.
                    offset += method.frames
                    continue
                action = self.fields(table, skill, metres_per_yard, slot=slot, npc_control=npc_control,
                                     traits=traits)
                stages.append((offset, action))
            elif method.triggers(10001):
                action = self._area(definition, slot, metres_per_yard, allow_locked=True,
                                    end_line=end_line, npc_control=npc_control, traits=traits)
                stages.append((offset, action))
                end_line = None
            else:
                server = [e for e in method.events if not 30000 <= parse_int(e[2] or "0") < 40000]
                if end_line:
                    raise ValueError(f"unconsumed end aim: {method.key}")
                if len(server) == 1 and server[0][2] == "10010" and server[0][1] == "4":
                    if any(v not in ("", "0") for v in method.row[16:]):
                        raise ValueError(f"unsupported preparation or recovery: {method.key}")
                    end_line = GroundLine.read(server[0], metres_per_yard, at_end=True)
                elif server:
                    stages.append((offset, self._positioning(skill, slot, method, server, metres_per_yard, traits=traits)))
                # BeHit reads the target posture and damage only on contact.
                # A visual-only method still consumes every frame, even with
                # knockback or knockdown columns copied from a nearby strike.
                elif (any(v not in ("", "0") for v in (*method.row[19:31], *method.row[35:]))
                      or any(not (v or "0").isdecimal() for v in (*method.row[16:19], *method.row[31:35]))):
                    raise ValueError(f"unsupported preparation or recovery: {method.key}")
            offset += method.frames
        if end_line or reach < 0 or not any(isinstance(s, ProjectileAction) or not s.positioning for _, s in stages):
            raise ValueError(f"invalid method sequence: {table}/{skill}")
        first = stages[0][1]
        if isinstance(first, AreaAction) and first.positioning and first.on_break:
            # Phase 5 runs on interruption only. The recovery stage uses
            # phase 4, which also runs on a normal exit.
            if (len(stages) != len(definition.methods)
                    or any(not isinstance(s, AreaAction) or s.on_break != first.on_break for _, s in stages[:-1])
                    or not isinstance(stages[-1][1], AreaAction)
                    or tuple(e.dispel for e in stages[-1][1].events) != first.on_break):
                raise ValueError(f"incomplete sequence cleanup {skill}")
        flags = parse_int(definition.methods[0].row[8] or "0")
        # A late poll can span a stationary hit and the entire lifetime
        # of its periodic loss. Drain that hit before recipient timers.
        ordered = npc_control and all(isinstance(s, AreaAction) and not s.travel for _, s in stages) and any(
            state.attributes and (state.attributes.first.loss or state.attributes.expiry or state.attributes.on_expiry)
            for _, stage in stages for state in self.hit_states(stage.method))
        # Interleave whole-scene probes and the fields they create on
        # their actual frames, including when a poll spans multiple launches.
        mixed = npc_control and any(isinstance(s, AreaAction) and s.method.scene_players
                                    and any(e.child for e in s.events) for _, s in stages)
        return SkillSequence(skill, reach, offset, flags, tuple(stages), entry_method=definition.methods[0],
                             orders_timers=ordered or mixed)

    @staticmethod
    def _refresh_interval(event):
        # CFlyUnitS::Trigger 10004 calls ReFindpath for the live target.
        # It does not launch a unit or perform a probe using columns 4..8.
        frames = parse_int(event[3] or "0")
        if frames <= 0 or any(v not in ("", "0") for v in event[9:]):
            raise ValueError(f"unsupported flight refresh: {event[0]}")
        return frames

    def _pursuit(self, definition, slot, trigger, unit, event_table, metres_per_yard, *, redirected=False):
        method = definition.methods[slot]
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
        lifetime = parse_int(unit[4] or "0")
        # CFlyUnitS::Hit can vanish on the first hit of the original
        # target even if the method allows more hits per recipient.
        stopping = unit[11] == unit[22] == "1" and (limit == 1 or redirected)
        spread = ("", "0", "360") if redirected else ("", "0")
        vanish = ("", "0", "1") if redirected else ("", "0")
        stop_flags = () if stopping else (unit[11], unit[22])
        if (not unit[2] or unit[3] != "2" or unit[13] != "1" or min(limit, repeats, lifetime) <= 0
                or trigger[5] not in spread or trigger[6] != "1"
                or trigger[7] not in (("", "0", "1", "7") if redirected else ("", "0", "1"))
                or (redirected and unit[19] != "2") or unit[25] not in vanish
                or unit[19] not in ("", "0", "1", "2") or parse_int(unit[14] or "0") < 0
                or any(v not in ("", "0", "0.0") for v in
                       (*trigger[9:], unit[10], unit[12], *unit[15:19], *unit[20:22], *unit[23:25], *unit[26:], *stop_flags))):
            raise ValueError(f"unsupported pursuing unit: {trigger[0]}")
        interval = hit = terminal = None
        for key in typed_value(unit[2], 4):
            event = self.manager.table(event_table).row(key).cells
            if 30000 <= parse_int(event[2]) < 40000:
                continue
            if event[1:3] == ("1", "10004") and interval is None:
                interval = self._refresh_interval(event)
            elif (redirected and stopping and not hit and not terminal and event[1:3] == ("4", "10001")
                  and event[4] == "0" and _hit_arc(event) == 180
                  and all(v in ("", "0") for v in (event[6], *event[8:]))):
                # EndTrigger uses the actual end frame, even with a nonzero interval column.
                terminal = AreaEvent(event, parse_int(event[5]) * metres_per_yard, 180)
            elif (stopping and hit and not terminal and event[1:4] == ("4", "10001", "0")
                  and event[4:] == hit.trigger[4:]):
                terminal = replace(hit, trigger=event)
            elif (event[1:3] == ("1", "10001") and hit is None and not terminal
                  and event[4] == ("0" if stopping else "1")
                  and _hit_arc(event) == 180 and all(v in ("", "0") for v in (event[6], *event[8:]))):
                hit = AreaEvent(event, parse_int(event[5]) * metres_per_yard, 180)
            else:
                raise ValueError(f"unsupported pursuit event: {key}")
        if (not interval or not (hit or terminal) or (hit or terminal).radius <= 0
                or stopping and terminal and repeats != 1
                or stopping and not terminal and (unit[19] != "2" or parse_int(hit.trigger[3]) != interval)
                or not stopping and parse_int(hit.trigger[3]) < parse_int(unit[14] or "0")):
            raise ValueError(f"invalid pursuit checks: {unit[1]}")
        frames = trigger_frames(1, parse_int(hit.trigger[3]), lifetime) if hit else ()
        step = LOGIC_STEP_MS / 1000
        events = (hit,) * len(frames)
        if terminal:
            # The end check shares the same target counter. Arrival can
            # bring it forward, but a prior hit consumes the only slot.
            frames += (lifetime,)
            events += (terminal,)
        timing = SkillTiming(lifetime * step, tuple(f * step for f in frames))
        spec = PursuitSpec(as_f32(float(unit[8])), interval, end_on_arrival=stopping)
        return AreaAction(definition.key, slot, method, timing, events,
                          0, limit, parse_int(method.row[8] or "0"), repeats, pursuit=spec,
                          nearby=redirected or (stopping and not terminal),
                          vanish_on_death=parse_int(unit[25] or "0") > 0)

    def _attached_expiry(self, definition, slot, launch, unit, release, scale):
        """A target-bound timer and its terminal area both follow the same target."""
        lifetime = parse_int(unit[4] or "0")
        if (launch[5:7] != ("0", "1") or launch[7] not in ("2", "3") or lifetime <= 0
                or release[1:4] != ("4", "10002", "0") or release[5:8] != ("0", "1", "1")
                or any(v not in ("", "0", "0.0") for v in
                       (*launch[9:], *release[9:], *unit[11:14], unit[15], unit[16], unit[18], *unit[20:]))):
            raise ValueError(f"unsupported attached timer {unit[1]}")
        leaf, bank = method_unit(self.manager, parse_int(release[4]))
        if leaf[10] != "1" or leaf[19] != "1" or any(leaf[i] not in ("", "0") for i in (12, 20)):
            raise ValueError(f"unsupported attached area {leaf[1]}")
        child = self._field(definition, slot, release, leaf, bank, scale)
        if not child or child.line or any(e.locked for e in child.events):
            raise ValueError(f"unsupported attached probe {leaf[1]}")
        delay = lifetime * LOGIC_STEP_MS / 1000
        timing = SkillTiming(delay + child.timing.duration, tuple(delay + t for t in child.timing.releases))
        return replace(child, timing=timing, nearby=True)

    def _arrival_field(self, definition, slot, launch, unit, bank, scale):
        """A straight unit whose only server event creates a stationary field at End."""
        events = [self.manager.table(bank).row(k).cells for k in typed_value(unit[2], 4)]
        release, = (e for e in events if not 30000 <= parse_int(e[2]) < 40000)
        method = definition.methods[slot]
        if (launch[5:8] != ("0", "1", "7") or release[1:4] != ("4", "10002", "0")
                or release[5:8] != ("0", "1", "0") or unit[22:24] != ("1", "2")
                or unit[11] not in ("0", "1") or parse_int(unit[21]) <= 0
                or any(v not in ("", "0", "0.0") for v in
                       (*launch[9:], *release[8:], unit[10], *unit[12:21], unit[24], *unit[26:],
                        *method.row[40:41]))):
            raise ValueError(f"unsupported terminal field: {unit[1]}")
        area, events = method_unit(self.manager, parse_int(release[4]))
        if any(area[i] not in ("", "0") for i in (10, 12, 20)):
            raise ValueError(f"unsupported terminal child: {area[1]}")
        child = self._field(definition, slot, release, area, events, scale)
        if not child or child.line or any(e.locked for e in child.events):
            raise ValueError(f"unsupported terminal probe: {area[1]}")
        spec = FlightSpec(as_f32(float(unit[8])), None, parse_int(unit[4]), False)
        return AreaEvent(launch, unit=unit, child=replace(child, nearby=True), delivery=spec)

    def _arrival_chain(self, definition, slot, events, scale):
        """Resolve ordered Vanish events and the immediate, collision-only relay."""
        state, impact, launch = events
        if (definition.methods[slot].target_mode != 1
                or state[1:5] != ("4", "20024", "0", "1")
                or impact[1:5] != ("4", "10001", "0", "0")
                or launch[1:4] != ("4", "10002", "0") or launch[6] != "1"
                or launch[7] not in ("", "0", "1")
                or any(v not in ("", "0") for v in (*state[6:], launch[5], *launch[8:]))):
            raise ValueError(f"unsupported flight exit: {state[0]}")
        stack = AttributeStack.health_penalty(self.manager, parse_int(state[5]))
        unit, bank = method_unit(self.manager, parse_int(launch[4]))
        # TimeLogic runs at creation, before a later Logic call could
        # move an attached unit. No repeated or delayed probes here.
        if (unit[3] != "0" or not unit[2] or parse_int(unit[4]) <= 0
                or unit[10] not in ("", "0", "1") or unit[20] != "1"
                or any(v not in ("", "0", "0.0") for v in (*unit[11:20], *unit[21:]))):
            raise ValueError(f"unsupported arrival relay: {unit[1]}")
        probe = self._collision_child(definition, slot, unit, bank, scale, arrival=True)
        if (probe.trigger[3] != "0" or not isinstance(probe.on_contact, AreaAction)
                or not probe.on_contact.flight):
            raise ValueError(f"unsupported arrival collision: {unit[1]}")
        method = definition.methods[slot]
        relay = AreaAction(definition.key, slot, method, SkillTiming(0, (0,)), (probe,), 0,
                           parse_int(method.row[11]), parse_int(method.row[8] or "0"),
                           parse_int(method.row[12]), nearby=True, vanish_on_death=False)
        return AreaEvent(state, target_stack=stack), AreaEvent(launch, unit=unit, child=relay)

    def _relay_flight(self, definition, slot, trigger, unit, bank, scale):
        """Fixed flights with a phase-4 launch and a new projection on the child."""
        method = definition.methods[slot]
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])

        def read(row, table):
            if (row[3] != "2" or row[19] != "2" or row[22:24] != ("1", "2")
                    or any(v not in ("", "0", "0.0") for v in (*row[11:14], *row[15:19], *row[20:22], *row[24:]))):
                raise ValueError(f"unsupported relay flight {row[1]}")
            spec = FlightSpec(as_f32(float(row[8])), None, parse_int(row[4]), False)
            events = [self.manager.table(table).row(k).cells for k in typed_value(row[2], 4)]
            return spec, [e for e in events if not 30000 <= parse_int(e[2]) < 40000]

        def stage(spec, probe, *, terminal=None, line=None):
            if (probe[1:3] != ("1", "10001") or probe[4] != "1" or _hit_arc(probe) != 180
                    or min(parse_int(probe[3]), parse_int(probe[5])) <= 0
                    or any(v not in ("", "0") for v in (probe[6], *probe[8:]))):
                raise ValueError(f"unsupported relay probe {probe[0]}")
            hit = AreaEvent(probe, parse_int(probe[5]) * scale, 180)
            events = (hit, terminal) if terminal else (hit,)
            return AreaAction(definition.key, slot, method, SkillTiming(0, (0,) * len(events)), events,
                              0, limit, parse_int(method.row[8] or "0"), repeats, line=line,
                              flight=spec, nearby=True, vanish_on_death=False)

        spec, (probe, launch) = read(unit, bank)
        if (min(limit, repeats) <= 0 or trigger[5:8] != ("0", "1", "1") or unit[5] != trigger[8]
                or any(v not in ("", "0") for v in (*trigger[9:], *launch[8:]))
                or launch[1:4] != ("4", "10002", "0") or launch[5:8] != ("0", "1", "4")):
            raise ValueError(f"unsupported relay launch {launch[0]}")
        leaf, leaf_table = method_unit(self.manager, parse_int(launch[4]))
        second, (project, tail) = read(leaf, leaf_table)
        if (leaf[10] != "0" or project[1:5] != ("0", "10010", "0", "2") or project[8] != "1"):
            raise ValueError(f"unsupported relay projection {project[0]}")
        line = GroundLine.read(project, scale)
        child = stage(second, tail, line=line)
        return stage(spec, probe, terminal=AreaEvent(launch, unit=leaf, child=child))

    def _saved_ray(self, definition, slot, trigger, unit, bank, scale, *, redirected=False):
        """A projection or a collision fixes the endpoint. No 10004 refresh."""
        if (not unit[2] or unit[3] != "2" or unit[13] not in ("0", "1", "2")
                or unit[19] not in ("0", "2") or unit[22] != "1"
                or trigger[7] not in ("", "0", "1") or parse_int(unit[14] or "0") < 0
                or parse_float(unit[17] or "0") < 0
                or any(v not in ("", "0", "0.0") for v in
                       (*trigger[9:], unit[10], unit[11], unit[12], unit[15], unit[16], unit[18],
                        unit[20], unit[21], *unit[23:]))):
            raise ValueError(f"unsupported saved ray: {trigger[0]}")
        count, sweep = parse_int(trigger[6]), parse_int(trigger[5] or "0")
        if not (count == 1 and not sweep or count > 1 and count - 1 <= sweep <= 360):
            raise ValueError(f"invalid saved ray spread: {trigger[0]}")
        method = definition.methods[slot]
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
        rows = (self.manager.table(bank).row(k).cells for k in typed_value(unit[2], 4))
        row, *rest = [r for r in rows if not 30000 <= parse_int(r[2]) < 40000]
        after_hit = None
        if redirected:
            # The parent's flag 20 suppresses its own damage. Only a successful
            # BeHit by the unflagged ray may run this phase-2 control.
            if (unit[13] != "2" or count != 1 or len(rest) != 1
                    or rest[0][1:5] != ("2", "20024", "0", "2")
                    or any(v not in ("", "0") for v in rest[0][7:])):
                raise ValueError(f"unsupported redirected ray: {unit[1]}")
            after_hit = HitState.collision(self.manager, rest[0])
            if not after_hit.controls or after_hit.attributes:
                raise ValueError(f"unsupported ray control: {unit[1]}")
        elif rest:
            raise ValueError(f"unsupported saved ray events: {unit[1]}")
        if (row[1:3] != ("1", "10001") or row[4] != "1" or _hit_arc(row) != 180
                or min(limit, repeats, parse_int(row[3]), parse_int(row[5])) <= 0
                or any(v not in ("", "0") for v in (row[6], *row[8:]))):
            raise ValueError(f"unsupported saved ray probe: {row[0]}")
        spec = FlightSpec(as_f32(parse_float(unit[8])), None, parse_int(unit[4]), False,
                          grounded=unit[13] == "2", routed=unit[13] == "1")
        probe = AreaEvent(row, parse_int(row[5]) * scale, 180, after_hit=after_hit)
        return AreaAction(definition.key, slot, method, SkillTiming(0, (0,)), (probe,),
                          0, limit, parse_int(method.row[8] or "0"), repeats, flight=spec,
                          nearby=True, vanish_on_death=False)

    def _flight(self, definition, slot, trigger, unit, event_table, metres_per_yard, *,
                npc_control=False, projected=False):
        """Straight movement with homing end checks or periodic fixed-path checks."""
        method = definition.methods[slot]
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
        if npc_control and not projected and unit[10] == "1" and unit[19] == unit[23] == "2":
            return self._relay_flight(definition, slot, trigger, unit, event_table, metres_per_yard)
        ground_ray = unit[13] == "2"
        # The fade interval and visual Y offset do not affect XZ ground checks.
        if projected and (unit[13] != "0" or unit[19] != "2" or unit[11] != "0" or unit[20] != "0"
                          or parse_int(unit[14] or "0") < 0 or parse_int(trigger[6]) < 2
                          or any(v not in ("", "0") for v in trigger[9:])):
            raise ValueError(f"unsupported projected ray: {trigger[0]}")
        offsets = unit[15:19] if projected else unit[14:19]
        if ground_ray:
            offsets = unit[15], unit[16], unit[18]
        if (not unit[2] or min(limit, repeats) <= 0 or unit[22] != "1"
                or parse_int(trigger[6] or "0") <= 0
                or not 0 <= parse_int(trigger[5] or "0") <= 360
                or trigger[7] not in (("2", "3") if projected else ("", "0", "1", "6", "7"))
                or unit[11] not in ("", "0", "1") or unit[23] not in ("", "0", "2")
                or unit[20] not in ("", "0", "1") or unit[13] not in ("", "0", "2")
                or any(v not in ("", "0", "0.0") for v in
                       (unit[10], unit[12], *offsets, unit[21], unit[24], *unit[26:]))):
            raise ValueError(f"unsupported flight: {trigger[0]}")
        interval = hit = burst = terminal = None
        rows = (self.manager.table(event_table).row(k).cells for k in typed_value(unit[2], 4))
        server = [e for e in rows if not 30000 <= parse_int(e[2] or "0") < 40000]
        chain = None
        if (npc_control and not ground_ray and unit[19] == "1" and unit[20] == "0"
                and len(server) == 4 and server[0][1:3] == ("1", "10004") and server[1][2] == "20024"):
            chain = self._arrival_chain(definition, slot, server[1:], metres_per_yard)
            server = [server[0], server[2]]
        for event in server:
            key = event[0]
            if event[1:3] == ("1", "10004") and interval is None:
                interval = self._refresh_interval(event)
            elif (unit[20] == "1" and event[1:4] == ("2", "10002", "0") and burst is None
                  and event[7] in ("", "0", "1") and all(v in ("", "0") for v in event[9:])):
                # A collision spawns a stationary unit at the missile, not
                # at the original target. Only accept independent leaf units.
                area, bank = method_unit(self.manager, parse_int(event[4]))
                if any(area[i] not in ("", "0") for i in (10, 12, 20)):
                    raise ValueError(f"unsupported collision field: {key}")
                burst = self._field(definition, slot, event, area, bank, metres_per_yard)
            elif (event[1:3] == ("4", "10001") and hit and hit.trigger[1] == "1" and terminal is None
                  and event[4] == "1" and _hit_arc(event) == 180 and parse_int(event[5] or "0") > 0
                  and all(v in ("", "0") for v in (event[6], *event[8:]))):
                terminal = AreaEvent(event, parse_int(event[5]) * metres_per_yard, 180)
            elif (event[2] == "10001" and event[1] in ("1", "4") and hit is None
                  and event[4] in ("0", "1") and all(v in ("", "0") for v in (event[6], *event[8:]))):
                hit = AreaEvent(event, parse_int(event[5]) * metres_per_yard, _hit_arc(event))
            else:
                raise ValueError(f"unsupported flight event: {key}")
        periodic = hit is not None and hit.trigger[1] == "1"
        if ground_ray and (not periodic or not terminal or unit[20] not in ("", "0")):
            raise ValueError(f"unsupported ground ray: {trigger[0]}")
        if projected and (not periodic or not interval):
            raise ValueError(f"missing projected ray probe or refresh: {trigger[0]}")
        if periodic and ((interval is not None and not projected) or hit.locked or parse_int(hit.trigger[3] or "0") <= 0
                         or unit[23] not in ("", "0")):
            raise ValueError(f"unsupported moving field: {trigger[0]}")
        if trigger[6] != "1" or trigger[5] not in ("", "0"):
            if not periodic or trigger[6] == "1" or parse_int(trigger[5] or "0") <= 0:
                raise ValueError(f"unsupported flight spread: {trigger[0]}")
        # CFlyUnitS::Hit checks column 11 independently of 10004.
        # A fixed shot keeps its endpoint but may end on its original target.
        spec = FlightSpec(as_f32(float(unit[8])), None if periodic else interval or 0,
                          parse_int(unit[4]), not periodic and unit[11] == "1", grounded=ground_ray,
                          saved_refresh=interval if projected else 0,
                          end_on_target=periodic and unit[11] == "1" and method.target_mode not in (7, 9))
        if unit[20] == "1":
            if not burst or not hit or periodic or any(event.locked for event in burst.events):
                raise ValueError(f"unsupported flight collision: {unit[1]}")
            hit = replace(hit, on_contact=burst)
        if hit is None:
            return None  # Companion flight with only 10004, e.g. the light beside a damaging orb.
        if hit.radius <= 0 or not 0 < hit.arc <= 180 or not hit.locked and hit.arc != 180:
            raise ValueError(f"invalid flight contact: {trigger[0]}")
        # Time and position depend on the projected path or actual arrival.
        events = (hit, terminal) if terminal else (hit,)
        if chain:
            events = (chain[0], hit, chain[1])
        return AreaAction(definition.key, slot, method, SkillTiming(0, (0,) * len(events)), events,
                          0, limit, parse_int(method.row[8] or "0"), repeats, flight=spec, nearby=periodic,
                          vanish_on_death=parse_int(unit[25] or "0") > 0)

    def _delayed_field(self, definition, slot, launch, warning, bank, metres_per_yard):
        """A stationary warning launches one independent area from the collision point."""
        if (warning[3] != "0" or launch[5:7] != ("0", "1") or not warning[2]
                or any(v not in ("", "0", "0.0") for v in
                       (*warning[10:19], *warning[20:25], *warning[26:]))):
            raise ValueError(f"unsupported field warning {warning[1]}")
        key, = typed_value(warning[2], 4)
        release = self.manager.table(bank).row(key).cells
        delay = parse_int(release[3])
        if (release[1:3] != ("0", "10002") or not 0 < delay <= parse_int(warning[4])
                or any(v not in ("", "0") for v in release[7:])):
            raise ValueError(f"unsupported delayed field event {key}")
        area, events = method_unit(self.manager, parse_int(release[4]))
        if (area[3] != "0" or any(area[i] not in ("", "0") for i in (10, 12, 20))):
            raise ValueError(f"unsupported delayed field {area[1]}")
        action = self._field(definition, slot, release, area, events, metres_per_yard, delayed=True)
        if not action or action.line or any(e.locked for e in action.events):
            raise ValueError(f"expected stationary area {area[1]}")
        # Warning and leaf are both fixed in space. Use the original skill
        # epoch for all pulses, including the leaf's age-zero contact.
        wait = delay * LOGIC_STEP_MS / 1000
        timing = SkillTiming(wait + action.timing.duration, tuple(wait + t for t in action.timing.releases))
        return replace(action, timing=timing, nearby=True)

    def _collision_child(self, definition, slot, unit, event_table, metres_per_yard, *, npc_control=False,
                         arrival=False):
        """Unit flag 20 suppresses direct Hit. Phase 2 can launch a child per collision."""
        events = [self.manager.table(event_table).row(k).cells for k in typed_value(unit[2], 4)]
        server = [e for e in events if not 30000 <= parse_int(e[2]) < 40000]
        if len(server) != 3:
            raise ValueError(f"unsupported collision event count: {unit[1]}/{len(server)}")
        probe, redirect, launch = server
        bypass = _terrain_bypass(probe, npc_control)
        locked = probe[4] == "0" and launch[2] == "20018" and definition.methods[slot].target_mode == 1
        periodic = (npc_control and probe[1] == "1" and unit[10] == "1" and unit[19] in ("", "0")
                    and launch[2] == "10002" and launch[7] in ("2", "3"))
        if (probe[2] != "10001" or (probe[1] != "0" and not periodic) or (probe[4] != "1" and not locked)
                or redirect[1:5] != ("2", "10011", "0", "2")
                or launch[1] != "2" or launch[2] not in ("10002", "20018") or launch[3] != "0"
                or launch[7] not in (("", "0", "1") if arrival else ("", "0", "1", "2", "3", "7"))
                or (arrival or launch[7] in ("", "0")) and (launch[2] != "10002" or launch[5:7] != ("0", "1"))
                or any(v not in ("", "0") for v in (probe[6], *redirect[5:8],
                                                       *redirect[9:], *launch[9:]))):
            raise ValueError(f"unsupported collision sequence: {unit[1]}")
        projectile, bank = method_unit(self.manager, parse_int(launch[4]))
        at_contact = launch[7] in ("2", "3")
        if launch[2] == "20018":
            child = ProjectileAction.from_release(self.manager, definition.key, slot, definition.methods[slot],
                                                 metres_per_yard, launch, collision=True)
        elif npc_control and launch[7] == "7" and projectile[3] == "2" and projectile[13] == "1":
            child = self._pursuit(definition, slot, launch, projectile, bank, metres_per_yard, redirected=True)
            if not child.pursuit.end_on_arrival or not child.events[0].locked:
                raise ValueError(f"expected locked pursuit: {unit[1]}")
        elif (npc_control and not arrival and not periodic and launch[7] in ("", "0", "1")
              and projectile[3] == projectile[13] == "2"):
            child = self._saved_ray(definition, slot, launch, projectile, bank, metres_per_yard, redirected=True)
        elif at_contact:
            rows = (self.manager.table(bank).row(k).cells for k in typed_value(projectile[2], 4))
            if any(e[2] == "10001" for e in rows):
                # 10011 mode 2 redirects the destination separately for each
                # collision. A direct probe and a warning are distinct paths.
                child = self._field(definition, slot, launch, projectile, bank, metres_per_yard,
                                    contact_path=(unit[1],), npc_control=npc_control)
            else:
                child = self._delayed_field(definition, slot, launch, projectile, bank, metres_per_yard)
        else:
            if projectile[3] != "2":
                raise ValueError(f"expected flight after collision: {unit[1]}")
            child = self._flight(definition, slot, launch, projectile, bank, metres_per_yard)
            if not child or child.flight.interval is None or not child.events[0].locked:
                raise ValueError(f"expected locked flight: {unit[1]}")
            # G_GetInitPos 0/1 starts at the parent. The collision can
            # select a bystander, so the flight must retain that lock
            # even when the target has no threat entry.
            if arrival or npc_control:
                child = replace(child, nearby=True)
        arc = _hit_arc(probe)
        radius = parse_int(probe[5]) * metres_per_yard
        if radius <= 0 or not 0 < arc <= 180:
            raise ValueError(f"invalid collision geometry: {unit[1]}")
        return AreaEvent(probe, radius, arc, on_contact=child, launch_from_source=launch[7] == "7",
                         launch_at_contact=at_contact, ignores_terrain=bypass)

    def _field(self, definition, slot, trigger, unit, event_table, metres_per_yard, *,
               delayed=False, contact_path=(), launch_frame=None, npc_control=False):
        """Compile stationary ground checks into an independent per-unit cast."""
        method = definition.methods[slot]
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
        lifetime = parse_int(unit[4] or "0")
        anchor = parse_int(trigger[7] or "0")
        bound = unit[12] == "1"
        remaining = method.frames - (parse_int(trigger[3] or "0") if launch_frame is None else launch_frame)
        # G_GetInitPos uses the launch anchor. A vertical effect
        # offset has no horizontal component in a type 1 ground check.
        offsets = unit[15:19]
        if (npc_control and anchor == 0 and unit[19] == "2" and unit[15] == "1"
                and unit[10] == unit[12] == unit[20] == "0" and parse_int(unit[17] or "0") >= 0):
            offsets = (unit[16], unit[18])
        if (npc_control and bound and anchor == 0 and unit[15] == "0" and unit[19] == "2"
                and unit[10] == "0" and method.scene_players and launch_frame is not None):
            # G_GetInitPos uses the source XZ. Y is visual for a type 1 ground probe.
            offsets = (unit[16], unit[18])
        if npc_control and contact_path and unit[15] == "0" and unit[19] == "2":
            # No horizontal displacement. The child uses its target's XZ.
            offsets = (unit[16], unit[18])
        # A source-attached sector keeps its creation yaw. Multi-unit
        # launches distribute independent checks around the same aim.
        attached_sector = (npc_control and anchor == 1 and unit[10] == "1" and not bound
                           and unit[19] in ("", "0") and unit[20] in ("", "0")
                           and unit[5] == trigger[8] and bool(method.triggers(10010))
                           and unit[2].isdigit() and all(v in ("", "0") for v in trigger[9:]))
        single = trigger[5] in ("", "0") and trigger[6] == "1"
        count = parse_int(trigger[6] or "0")
        spread = attached_sector and 1 < count and count - 1 <= parse_int(trigger[5] or "0") <= 360
        if (unit[3] != "0" or lifetime < 0 or not unit[2] or min(limit, repeats) <= 0
                or not (single or spread) or anchor not in (0, 1, 2, 3, 4, 6, 7)
                or unit[19] not in ("", "0", "1", "2")
                or unit[12] not in ("", "0", "1")
                or any(v not in ("", "0", "0.0") for v in (unit[11], unit[13], *offsets, *unit[21:25], *unit[26:]))):
            raise ValueError(f"unsupported stationary field: {trigger[0]}")
        events = [self.manager.table(event_table).row(k).cells for k in typed_value(unit[2], 4)]
        server = [e for e in events if not 30000 <= parse_int(e[2] or "0") < 40000]
        if spread and (len(server) != 1 or server[0][1:3] != ("0", "10001") or server[0][4] != "1"):
            raise ValueError(f"unsupported sector spread: {unit[1]}")
        collision_state = None
        if contact_path and (unit[1] in contact_path or anchor not in (2, 3) or bound
                             or unit[10] not in ("", "0") or unit[20] not in ("", "0")
                             or any(v not in ("", "0") for v in trigger[9:])
                             or not any(e[2] == "10001" for e in server)):
            raise ValueError(f"unsupported contact field: {unit[1]}")
        attached_probe = False
        if (npc_control and unit[10] == "1" and anchor in (0, 1) and len(server) == 3
                and server[0][2] == "10001" and server[0][4] == "1" and server[2][2] == "10002"):
            immediate = server[0][1] == server[0][3] == "0"
            at_contact = server[2][7] in ("2", "3")
            if unit[19] == "1":
                attached_probe = immediate and at_contact
            elif unit[19] in ("", "0"):
                attached_probe = (immediate and server[2][7] == "7") or (server[0][1] == "1" and at_contact)
        collision = (unit[20] == "1" and (unit[10] in ("", "0") or attached_probe) and not bound
                     and (anchor in (0, 1, 2, 3) or npc_control and anchor in (6, 7)))
        after_hit = None
        if (npc_control and bound and unit[10] == "1" and anchor == 1 and unit[19] in ("", "0")
                and unit[20] in ("", "0") and len(server) == 2 and server[0][1:3] == ("1", "10001")
                and server[0][4] == "1" and server[1][1:5] == ("2", "20024", "0", "2")
                and all(v in ("", "0") for v in server[1][6:])):
            # An ordinary unit executes phase 2 only after BeHit succeeds.
            after_hit = HitState.collision(self.manager, server[1])
            if (not after_hit.attributes or after_hit.controls or after_hit.changes_limits
                    or after_hit.attributes.expiry or after_hit.attributes.end_control or after_hit.attributes.on_expiry):
                raise ValueError(f"unsupported post-hit state {unit[1]}")
            server = server[:1]
        if (collision and len(server) == 2 and server[0][1:3] == ("1", "10001")
                and server[1][1:3] == ("2", "20024") and server[1][4] == "2"
                and server[1][3] in ("0", server[0][3])
                and all(v in ("", "0") for v in server[1][6:])):
            # Phase 2 is invoked by Hit. Its frame column does not add
            # another timer on top of the periodic 10001 probe.
            collision_state = HitState.collision(self.manager, server[1])
            stack = collision_state.attributes
            if not stack or not (stack.end_control or stack.first.loss and not collision_state.controls):
                raise ValueError(f"unsupported collision marker {unit[1]}")
            server = server[:1]
        elif collision:
            probe = self._collision_child(definition, slot, unit, event_table, metres_per_yard, npc_control=npc_control)
            frames = trigger_frames(parse_int(probe.trigger[1]), parse_int(probe.trigger[3] or "0"), lifetime)
            step = LOGIC_STEP_MS / 1000
            timing = SkillTiming(lifetime * step, tuple(at * step for at in frames))
            return AreaAction(definition.key, slot, method, timing, (probe,) * len(frames),
                              0, limit, parse_int(method.row[8] or "0"), repeats,
                              nearby=probe.launch_at_contact or (npc_control and not probe.locked),
                              vanish_on_death=parse_int(unit[25] or "0") > 0)
        if not collision_state and unit[20] not in ("", "0"):
            # A collision-only probe that redirects to the touched object
            # for a client effect. No server Hit or child skill follows it.
            if (unit[20] == "1" and len(server) == 2 and server[0][1:5] == ("0", "10001", "0", "1")
                    and server[1][1:5] == ("2", "10011", "0", "2")
                    and all(v in ("", "0") for v in (*server[1][5:8], *server[1][9:]))
                    and any(e[1:3] == ("2", "30008") for e in events)):
                return None
            raise ValueError(f"unsupported collision unit: {unit[1]}")
        timeline = []
        line = None
        gates = {}
        contact_loss = None
        if delayed:
            gates = _interval_switches(server, lifetime, "10001")
            for e in server:
                if e[2] == "20012":
                    if contact_loss:
                        raise ValueError(f"multiple field scripts {unit[1]}")
                    contact_loss = ContactLoss.read(self.manager, e)
            server = [e for e in server if e[2] not in ("10005", "20012")]
        if len(server) == 3 and server[0][2] == "10010":
            projection, probe, redirect = server
            line = GroundLine.read(projection, metres_per_yard)
            # The phase-2 destination is the last contact, used only by
            # visual triggers. Reject subsequent server actions and retargets.
            if (line.anchor or line.rotation or line.spread or anchor != 0 or unit[10] != "1"
                    or probe[1:5] != ("0", "10001", "0", "1")
                    or redirect[1:5] != ("2", "10011", "0", "2")
                    or any(v not in ("", "0") for v in (*redirect[5:8], *redirect[9:]))):
                raise ValueError(f"unsupported projected field: {unit[1]}")
            server = [probe]
        for event in server:
            key = event[0]
            if npc_control and event[1:3] in (("3", "10002"), ("4", "10002")):
                # EndTrigger selects the phase list directly. Column 3 is
                # not a second delay, even if it differs from the lifetime.
                if (bound or not lifetime or delayed or unit[10] not in ("", "0")
                        or event[7] not in ("", "0", "1") or any(v not in ("", "0") for v in event[8:])):
                    raise ValueError(f"unsupported expiry launch {key}")
                leaf, bank = method_unit(self.manager, parse_int(event[4]))
                if (leaf[1] in (*contact_path, unit[1]) or leaf[3] != "0"
                        or any(leaf[i] not in ("", "0") for i in (10, 12, 20))):
                    raise ValueError(f"unsupported expiry unit {leaf[1]}")
                # Compile a terminal stationary child. Its target counts
                # start empty, even if the parent already hit the same actor.
                action = self._field(definition, slot, event, leaf, bank, metres_per_yard)
                if not action or action.line or any(e.non_contact or e.locked for e in action.events):
                    raise ValueError(f"unsupported expiry area {leaf[1]}")
                child = replace(action, nearby=True)
                timeline.append((lifetime, int(event[1]), AreaEvent(event, unit=leaf, child=child)))
                continue
            if contact_path and event[1:3] == ("0", "10002"):
                # A fixed-time launch is independent of any earlier hit.
                # Track ancestors, not siblings, to reject cyclic definitions.
                leaf, bank = method_unit(self.manager, parse_int(event[4]))
                action = self._field(definition, slot, event, leaf, bank, metres_per_yard,
                                     contact_path=(*contact_path, unit[1]))
                frame, = trigger_frames(0, parse_int(event[3] or "0"), lifetime)
                timeline.append((frame, 0, AreaEvent(event, unit=leaf, child=action)))
                continue
            arc = _hit_arc(event)
            sector = (npc_control and event[4] == "1" and (after_hit is not None or attached_sector or
                      anchor == 4 and unit[19] == "2" and event[1] == "0" and method.triggers(10010)))
            if (npc_control and event[2] == "10001" and event[4] == "7" and arc == 180
                    and anchor in (0, 1) and unit[10] == "0" and unit[19] == "2" and not bound
                    and not (gates or contact_loss or collision_state or after_hit)):
                probe = AreaEvent.ground_segment(event, metres_per_yard)
                for at in _enabled_frames(event, lifetime, gates):
                    timeline.append((at, parse_int(event[1]), probe))
                continue
            if (event[2] != "10001" or event[4] not in ("0", "1") or not 0 < arc <= 180
                    or (arc != 180 and not sector and not line and not (contact_path and event[4] == "0"))
                    or event[6] not in ("", "0")):
                raise ValueError(f"unsupported field event: {key}")
            bypass = _terrain_bypass(event, npc_control)
            radius = parse_int(event[5] or "0") * metres_per_yard
            if radius <= 0:
                raise ValueError(f"invalid field radius: {key}")
            phase = parse_int(event[1] or "0")
            if gates and phase != 1:
                raise ValueError(f"expected interval trigger {key}")
            for at in _enabled_frames(event, lifetime, gates):
                # Creation runs synchronously. On later polls the parent's
                # timeout precedes a requeued pulse on the same frame.
                if not bound or at == 0 or at < remaining:
                    timeline.append((at, phase, AreaEvent(event, radius, arc, contact_loss=contact_loss,
                                                         collision_state=collision_state, after_hit=after_hit,
                                                         ignores_terrain=bypass)))
        if not timeline:
            raise ValueError(f"empty field: {trigger[0]}")
        timeline.sort(key=lambda item: item[:2])
        step = LOGIC_STEP_MS / 1000
        duration = min(lifetime, remaining) if bound else lifetime
        timing = SkillTiming(duration * step, tuple(frame * step for frame, _, _ in timeline))
        return AreaAction(definition.key, slot, method, timing, tuple(event for _, _, event in timeline),
                          0, limit, parse_int(method.row[8] or "0"), repeats, line=line, bound_to_method=bound,
                          # CNormalUnitS::HitDetection uses SearchBox for type 1, even
                          # when a non-collision launch placed the field on the victim.
                          nearby=bool(contact_path) or any(e.spatial_probe for _, _, e in timeline),
                          vanish_on_death=parse_int(unit[25] or "0") > 0)

    def fields(self, table, skill, metres_per_yard, *, slot=None, npc_control=False, scripted=None, traits=None):
        definition = self[table, skill]
        slot = definition.resolve_slot(slot)
        method = definition.methods[slot]
        timeline = []
        intervals = []
        on_break = []
        gates = _interval_switches(method.events, method.frames, "10002") if npc_control else {}
        travel = None
        for event in method.events:
            if 30000 <= parse_int(event[2] or "0") < 40000:
                continue
            if traits and event[1:3] == ("5", "20006"):
                on_break.append(self._remove_trait(event, traits))
                continue
            if travel:
                raise ValueError(f"server event after field movement: {method.key}")
            if npc_control and event[2] == "10005":
                continue  # Already validated against this method's interval launches.
            if npc_control and event[1:3] == ("0", "20013") and 0 <= parse_int(event[3] or "0") <= method.frames:
                continue  # AddTalismanSkill requires a player source.
            if npc_control and event[1:3] == ("1", "10002"):
                unit, bank = method_unit(self.manager, parse_int(event[4]))
                if (unit[3] != "0" or method.triggers(10007)
                        or any(v not in ("", "0") for v in event[9:])):
                    raise ValueError(f"unsupported interval unit: {event[0]}")
                # An unbound template can be shared. Each placement still
                # creates a new cast with its own origin, hit limits and age.
                child = None
                for at in _enabled_frames(event, method.frames, gates):
                    if child is None or unit[12] == "1":
                        child = self._field(definition, slot, event, unit, bank, metres_per_yard, launch_frame=at)
                    intervals.append((at, AreaEvent(event, unit=unit, child=child)))
                continue
            if npc_control and event[2] == "10007":
                travel = SkillTravel.read(event, method.frames)
                if (not travel.frame or not timeline or not timeline[-1][1].line
                        or any(at > travel.frame for at, _ in timeline)
                        or any(e.child and at != travel.frame for at, e in timeline)
                        or any(e.child and not e.delivery and
                               (e.unit[10] != "1" or e.unit[19] not in ("", "0") or e.child.flight or e.child.pursuit)
                               for _, e in timeline)):
                    raise ValueError(f"unsupported field movement: {method.key}")
                timeline.append((travel.frame, AreaEvent(event)))
                continue
            if scripted and event in scripted:
                item = scripted[event]
                if item is not None:
                    at = method.frames if item.retire_source else parse_int(event[3] or "0")
                    trigger_frames(0, at, method.frames)
                    timeline.append((at, item))
                continue
            if event[2] == "10010":
                line = GroundLine.read(event, metres_per_yard, scheduled=True,
                                       saved_aim=npc_control and scripted is not None)
                at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                timeline.append((at, AreaEvent(event, line=line)))
                continue
            if (npc_control and event[1:3] == ("0", "20024") and event[4] == "1"
                    and definition.group[23] == "1" and all(v in ("", "0") for v in event[7:])):
                # Mode 1 targets the locked recipient, not every contact of a
                # sibling unit. AttributeStack applies the family priority rule.
                group = parse_int(event[5])
                try:
                    state = HitState.read(self.manager, group, 100, 0)
                except KeyError as exc:
                    raise ValueError(f"missing target state {group}") from exc
                stack = state.attributes
                duration = parse_int(event[6] or "0")
                if (not stack or state.changes_limits or stack.expiry or stack.end_control or stack.on_expiry
                        or any(layer.loss or duration not in (0, layer.duration)
                               for layer in (stack.first, *stack.transitions.values()))):
                    raise ValueError(f"unsupported scheduled target state {group}")
                at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                timeline.append((at, AreaEvent(event, target_stack=stack)))
                continue
            if (npc_control and event[2] == "20024" and event[1] in ("", "0")
                    and event[4] in ("", "0") and int(event[5] or 0) > 0
                    and all(v in ("", "0") for v in event[6:])):
                try:
                    state = SelfState.read(self.manager, parse_int(event[5]))
                except LookupError as exc:
                    raise ValueError(f"missing field self-state {event[5]} in {method.key}") from exc
                at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                timeline.append((at, AreaEvent(event, self_state=state)))
                continue
            if (npc_control and event[1:3] == ("2", "20008") and method.triggers(20018)
                    and not method.triggers(10001)):
                # No collision on the parent. CMethodUnit::GetTriggerData
                # reads the unit's own phase-2 list, not the parent's.
                continue
            server_unit = npc_control and event[2] == "20018" and all(v in ("", "0") for v in event[9:])
            if (event[2] != "10002" and not server_unit) or event[1] not in ("", "0"):
                raise ValueError(f"unsupported field launch: {method.key}")
            unit, bank = method_unit(self.manager, parse_int(event[4]))
            if (npc_control and event[2] == "10002" and unit[3] == "0" and unit[10] == unit[19] == "1"
                    and unit[2].isdigit()):
                release = self.manager.table(bank).row(parse_int(unit[2])).cells
                if release[1:3] == ("4", "10002"):
                    child = self._attached_expiry(definition, slot, event, unit, release, metres_per_yard)
                    at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                    timeline.append((at, AreaEvent(event, unit=unit, child=child)))
                    continue
            if npc_control and event[2] == "10002" and unit[3] == "2" and unit[13] == "0" and unit[21] not in ("", "0"):
                item = self._arrival_field(definition, slot, event, unit, bank, metres_per_yard)
                at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
                timeline.append((at, item))
                continue
            if (npc_control and unit[3] == "2" and unit[13] == unit[22] == "1" and unit[2].isdigit()
                    and unit[11] == "0" and not method.triggers(10007)
                    and any(t <= parse_int(event[3] or "0") and e.line for t, e in timeline)):
                child = self._saved_ray(definition, slot, event, unit, bank, metres_per_yard)
            elif npc_control and unit[3] == "2" and unit[13] == "1":
                child = self._pursuit(definition, slot, event, unit, bank, metres_per_yard)
            else:
                build = self._flight if unit[3] == "2" else self._field
                child = build(definition, slot, event, unit, bank, metres_per_yard, npc_control=npc_control)
            at, = trigger_frames(0, parse_int(event[3] or "0"), method.frames)
            timeline.append((at, AreaEvent(event, unit=unit, child=child)))
        timeline.extend(intervals)  # Stable sort leaves same-frame fixed events first.
        if not any(event.child or event.retire_source for _, event in timeline):
            raise ValueError(f"missing field: {method.key}")
        timeline.sort(key=lambda item: item[0])
        aimed = False
        for index, (at, event) in enumerate(timeline):
            if event.line:
                aimed = True
            elif event.child and event.child.flight and event.child.flight.interval is None and not aimed:
                # Without SetAttackAreaPos, GetAttackAreaPos reads GetDestCha
                # at creation. A fan takes a single sample for all its rays.
                count = parse_int(event.trigger[6])
                spread = parse_int(event.trigger[5] or "0")
                if (not npc_control or method.target_mode not in (1, 7, 9) or not count - 1 <= spread <= 360
                        or event.trigger[7] not in ("", "0", "1")
                        or event.unit[20] not in ("", "0") or event.child.flight.saved_refresh
                        or event.unit[19] not in ("", "0", "2") or event.child.flight.routed or travel):
                    raise ValueError(f"moving field requires a preceding attack point: {method.key}")
                # Modes 7 and 9 received their ground point from GetSkillTarget.
                timeline[index] = at, replace(event, sample_at_launch=method.target_mode == 1,
                                              child=replace(event.child, nearby=True))
        step = LOGIC_STEP_MS / 1000
        reach = parse_int(method.row[10] or "0") * metres_per_yard
        if reach < 0:
            raise ValueError(f"invalid field range: {method.key}")
        timing = SkillTiming(method.frames * step, tuple(at * step for at, _ in timeline))
        centred = (npc_control and definition.group[23:24] == ("4",) and not travel
                   and all(e.child and e.trigger[7] == "1" and e.unit[3] == "0" for _, e in timeline))
        if centred:
            timeline = [(at, replace(e, child=replace(e.child, nearby=True))) for at, e in timeline]
        return AreaAction(skill, slot, method, timing, tuple(event for _, event in timeline),
                          reach, 0, parse_int(method.row[8] or "0"), 0, travel=travel, self_target=centred,
                          on_break=tuple(on_break))

    def player_probes(self, table, skill, metres_per_yard, *, slot):
        """Compile just the area probes of a method whose player controller handles the other events."""
        definition = self[table, skill]
        method = definition.methods[slot]
        probes = method.triggers(10001)
        if not probes or any(e[4] != "1" for e in probes):
            raise ValueError(f"expected ordinary area probes: {method.key}")
        methods = list(definition.methods)
        methods[slot] = replace(method, events=tuple(probes))
        action = self._area(replace(definition, methods=tuple(methods)), slot, metres_per_yard, allow_locked=False)
        return replace(action, method=method)

    def _paired_defense(self, method, trigger):
        # Only hidden, purely defensive traits with an explicit same-method Vanish.
        group = parse_int(trigger[5])
        exits = method.triggers(20006)
        if (len(exits) != 1 or exits[0][1:7] != ('4', '20006', '0', '0', '0', trigger[5])
                or any(v not in ('', '0') for v in (*trigger[6:], *exits[0][7:]))):
            raise ValueError(f'unsupported area trigger: {trigger[0]}')
        family = self.manager.table(205).row(group).cells
        children = typed_value(family[3], 4)
        if (family[4] != '-1' or not children or any(v not in ('', '0') for v in family[13:18])):
            raise ValueError(f'unsupported hidden defense: {group}')
        duration = method.frames * (LOGIC_STEP_MS / 1000)
        traits = False
        for key in children:
            row = self.manager.table(204).row(key).cells
            seconds = parse_int(row[2] or '0')
            if (row[3] not in ('', '0', '59', '61', '62', '63', '64', '65', '69')
                    or any(v not in ('', '0', '*') for v in (*row[4:6], *row[7:]))
                    or seconds < -1 or 0 < seconds < duration):
                raise ValueError(f'unsupported defense child: {key}')
            traits |= row[3] not in ('', '0')
        if not traits or duration <= 0:
            raise ValueError(f'empty hidden defense: {group}')
        return SelfState(group, duration, 0, 0)

    def area(self, table, skill, metres_per_yard, *, slot=None, npc_threat=False, npc_source=False):
        """Compile sweeps, repeated contacts and attacks along a movement path."""
        definition = self[table, skill]
        slot = definition.resolve_slot(slot)
        # Multiple probes in one method share its hit limits. Each probe can
        # independently use the initial lock or search the attacker's arc.
        repeated = len(definition.methods[slot].triggers(10001)) > 1
        exit_dispel = npc_source and any(e[1] == "4" for e in definition.methods[slot].triggers(20006))
        return self._area(definition, slot, metres_per_yard, allow_locked=repeated or npc_threat or exit_dispel,
                          npc_threat=npc_threat, npc_source=npc_source)

    def _area(self, definition, slot, metres_per_yard, *, allow_locked, end_line=None, npc_control=False,
              checked_jumps=None, npc_threat=False, summoned=False, traits=None, npc_source=False, countdown=None):
        method = definition.methods[slot]
        on_break = []
        limit, repeats = (parse_int(v or "0") for v in method.row[11:13])
        events = []
        hits = 0
        travel = None
        line = end_line
        control = HitControl.read(self.manager, method) if npc_control and method.triggers(20024) else None
        contact_threat = None
        contact_defense = None
        dismount = False
        if method.scene_players and (
                not (npc_control or npc_source or npc_threat) or method.target_mode not in (1, 4)
                or not method.allows_hostile(player=True)
                or any(e[2] not in ("10001", "20008") and not (npc_control and e[1:3] == ("1", "10002"))
                       and not 30000 <= int(e[2]) < 40000
                       for e in method.events)
                or any(e[4] != "5" for e in method.triggers(10001))):
            raise ValueError(f"unsupported scene player method: {method.key}")
        preceding_jumps = 0
        triggers = [e for e in method.events if not 30000 <= parse_int(e[2] or "0") < 40000]
        pursuit = None
        # 10011 mode 0 makes the caster the destination of 20001. Only
        # collapse a terminal pair when no intervening trigger can retarget
        # a contact, and the method cannot jump or continue after death.
        terminal = None
        if ((npc_source or npc_control) and method.target_mode in (1, 4)
                and not method.car_source and slot == len(definition.methods) - 1
                and len(triggers) >= 2 and triggers[-2][2] == "10011" and triggers[-1][2] == "20001"):
            redirect, death = triggers[-2:]
            def deadline(e):
                if e[1] == "4":
                    return method.frames, 4  # Exit ignores the fixed-frame column.
                if e[1] == "0" and 0 <= parse_int(e[3] or "0") <= method.frames:
                    return parse_int(e[3] or "0"), 0
                raise ValueError(f"unsupported source death phase: {e[0]}")
            if (redirect[4] != "0" or death[4] not in ("0", "1", "2")
                    or any(v not in ("", "0") for v in (*redirect[5:], *death[5:]))
                    or deadline(redirect) > deadline(death)
                    or any(e[2] not in ("10001", "10007", "10010") or deadline(e) > deadline(redirect)
                           for e in triggers[:-2])):
                raise ValueError(f"unsupported source death order: {method.key}")
            terminal = (*deadline(death), AreaEvent(death, death_reason=parse_int(death[4])))
            triggers = triggers[:-2]
        if npc_threat and len(triggers) == 3:
            probe, redirect, launch = triggers
            if (probe[1:3] == ("0", "10001") and probe[4] == "1"
                    and redirect[1:5] == ("2", "10011", "0", "2")
                    and launch[1:4] == ("2", "10002", "0") and launch[7] in ("", "0")
                    and all(v in ("", "0") for v in (*redirect[5:], *launch[8:]))):
                # Phase 2 changes the destination to the successful collision
                # before creating a unit. This is not a timed caster launch.
                unit, bank = method_unit(self.manager, parse_int(launch[4]))
                pursuit = self._pursuit(definition, slot, launch, unit, bank, metres_per_yard, redirected=True)
                triggers = [probe]
        for trigger in triggers:
            kind = parse_int(trigger[2] or "0")
            frame = parse_int(trigger[3] or "0")
            phase = parse_int(trigger[1] or "0")
            if countdown and kind == 20012 and phase == 0:
                at, = trigger_frames(phase, frame, method.frames)
                events.append((at, phase, AreaEvent(trigger, countdown=countdown)))
                continue
            if ((npc_control or npc_threat) and kind == 20008 and trigger[4] == "1"
                    and trigger[5] in ("", "0", "1") and all(v in ("", "0") for v in trigger[7:])):
                # Phase 2 runs once per successful collision. Timed triggers
                # address the last successful collision at their own deadline.
                delta, percentage = parse_int(trigger[6] or "0"), trigger[5] == "1"
                if phase == 2 and not frame and contact_threat is None:
                    contact_threat = delta, percentage
                    continue
                if phase == 0 or (phase == 4 and not frame):
                    at = method.frames if phase == 4 else trigger_frames(phase, frame, method.frames)[0]
                    # An earlier successful exit jump resets the collision ID.
                    # Resolve only guards that depend on the source here.
                    guards = tuple(checked_jumps[:preceding_jumps]) if phase == 4 and preceding_jumps else ()
                    if any(j.condition not in (0, 1, 2, 6) for j in guards):
                        raise ValueError(f"unsupported threat exit order: {trigger[0]}")
                    events.append((at, phase, AreaEvent(trigger, threat_delta=delta,
                                                        threat_percentage=percentage, threat_guards=guards)))
                    continue
                raise ValueError(f"unsupported threat trigger: {trigger[0]}")
            if (npc_source and not summoned and len(definition.methods) == 1
                    and trigger[1:6] == ('2', '20024', '0', '0', '5002')
                    and all(v in ('', '0') for v in trigger[6:])
                    and [e[2] for e in method.events if not 30000 <= int(e[2]) < 40000]
                    == ['10001', '20024']):
                contact_defense = SelfState.read(self.manager, 5002)
                if contact_defense != SelfState(5002, 5, 0, 0, 15002):
                    raise ValueError('unexpected contact defense: 5002')
                continue
            if (npc_source and len(definition.methods) == 1 and kind == 20024
                    and trigger[1:5] == ('0', '20024', '0', '0') and len(method.triggers(20024)) == 1
                    and method.triggers(20006)):
                state = self._paired_defense(method, trigger)
                events.append((0, 0, AreaEvent(trigger, self_state=state)))
                continue
            if (npc_source and kind == 20006 and phase == 4 and not frame
                    and trigger[4:6] == ("0", "0") and all(v in ("", "0") for v in trigger[7:])):
                # Vanish removes a specific state from the caster even
                # when the preceding probe missed its target.
                rule = StateDispel.compile(self.manager, trigger, 0)
                events.append((method.frames, phase, AreaEvent(trigger, dispel=rule)))
                continue
            if (npc_control and kind == 20006 and not phase and trigger[4:6] == ("0", "1")
                    and all(v in ("", "0") for v in trigger[8:])):
                at, = trigger_frames(phase, frame, method.frames)
                rule = StateDispel.compile(self.manager, trigger, parse_int(trigger[7] or "0"))
                events.append((at, phase, AreaEvent(trigger, dispel=rule)))
                continue
            if traits and kind == 20006 and phase == 5:
                on_break.append(self._remove_trait(trigger, traits))
                continue
            if npc_control and checked_jumps is not None and method.target_mode == 1:
                if (kind == 20010 and not phase and trigger[4] == "1" and parse_int(trigger[5]) > 0
                        and all(v in ("", "0") for v in trigger[6:])):
                    at, = trigger_frames(phase, frame, method.frames)
                    events.append((at, phase, AreaEvent(trigger, target_rage=parse_int(trigger[5]))))
                    continue
                if phase == 2 and not frame and all(v in ("", "0") for v in trigger[5:]):
                    if kind == 20023 and trigger[4] == "1" and not dismount:
                        dismount = True
                        continue
                    # A terminal redirect to the one locked collision cannot
                    # change the recipient of any subsequent trigger here.
                    if kind == 10011 and trigger[4] == "2" and dismount and trigger == method.events[-1]:
                        continue
            if checked_jumps is not None and kind == 10006:
                if phase == 4:
                    preceding_jumps += 1
                continue
            if control and kind in (20024, 20026):
                continue  # Run once on a successful contact, never as a timed event.
            if npc_control and kind == 20018 and method.target_mode == 1:
                shot = ProjectileAction.from_release(self.manager, definition.key, slot, method, metres_per_yard, trigger)
                delay, = shot.timing.releases
                events.append((round(delay * 1000 / LOGIC_STEP_MS), phase, AreaEvent(trigger, projectile=shot)))
                hits += 1
                continue
            if (npc_control or npc_threat or npc_source) and kind == 20013 and not phase and 0 <= frame <= method.frames:
                continue  # AddTalismanSkill only runs for a player source.
            stationary = not method.triggers(10007)
            if (kind == 10010 and travel is None
                    and (line is None or ((npc_control or npc_threat) and stationary
                                          and not line.at_end and method.triggers(10002)))):
                line = GroundLine.read(trigger, metres_per_yard, scheduled=True)
                if stationary or frame or summoned:
                    at, = trigger_frames(phase, frame, method.frames)
                    events.append((at, phase, AreaEvent(trigger, line=line)))
                continue
            if (npc_source and kind == 20026 and not phase and len(events) == 1
                    and events[0][2].line and events[0][0] <= frame and not line.anchor
                    and trigger[4:6] == ("1", "1") and all(v in ("", "0") for v in trigger[6:])):
                # A scheduled transfer uses the method destination. It
                # neither consumes a hit slot nor executes BeHit callbacks.
                at, = trigger_frames(phase, frame, method.frames)
                events.append((at, phase, AreaEvent(trigger)))
                continue
            if kind == 10007:
                if travel is not None:
                    raise ValueError(f"multiple skill movements: {method.key}")
                if (summoned and not phase and 0 < frame <= method.frames and trigger[4] == "6"
                        and line and line.anchor == 2 and not line.distance
                        and all(v in ("", "0") for v in trigger[5:])):
                    travel = SkillTravel(6, 0, 0, frame)
                else:
                    travel = SkillTravel.read(trigger, method.frames)
                if any(at > frame and e.line for at, _, e in events):
                    raise ValueError(f"aim follows skill movement: {method.key}")
                if frame:
                    if not line or line.at_end:
                        raise ValueError("delayed movement requires a fixed aim")
                    events.append((frame, phase, AreaEvent(trigger)))
                continue
            if npc_control and method.scene_players and kind == 10002 and phase == 1:
                unit, bank = method_unit(self.manager, parse_int(trigger[4]))
                if (unit[12] != "1" or unit[10] != "0" or unit[19] != "2" or unit[20] != "0"
                        or any(v not in ("", "0") for v in trigger[7:])):
                    raise ValueError(f"unsupported scene interval field: {trigger[0]}")
                for at in trigger_frames(phase, frame, method.frames):
                    child = self._field(definition, slot, trigger, unit, bank, metres_per_yard,
                                        launch_frame=at, npc_control=True)
                    events.append((at, phase, AreaEvent(trigger, unit=unit, child=child)))
                continue
            if kind == 10002 and phase == 0:
                key = parse_int(trigger[4])
                unit, bank = method_unit(self.manager, key)
                if ((npc_control or npc_threat) and stationary and unit[3] == "2" and unit[22] == "1"
                        and unit[2].isdigit() and trigger[7] in ("", "0", "1")
                        and any(t <= frame and e.line for t, _, e in events)):
                    child = self._saved_ray(definition, slot, trigger, unit, bank, metres_per_yard)
                    at, = trigger_frames(phase, frame, method.frames)
                    events.append((at, phase, AreaEvent(trigger, unit=unit, child=child)))
                    continue
                if (npc_control or npc_threat) and unit[3] == "2" and unit[13] == "1":
                    child = self._pursuit(definition, slot, trigger, unit, bank, metres_per_yard)
                    at, = trigger_frames(phase, frame, method.frames)
                    events.append((at, phase, AreaEvent(trigger, unit=unit, child=child)))
                    continue
                projected = (npc_threat and method.target_mode == 1 and unit[13] == "0"
                             and trigger[7] in ("2", "3") and int(trigger[6] or 0) > 1)
                if (stationary and unit[3] == "2" and (projected or npc_control and unit[13] == "2")
                        and any(t == frame and e.line for t, _, e in events)):
                    # Projection and launch share the frame, in trigger order.
                    child = self._flight(definition, slot, trigger, unit, bank, metres_per_yard, projected=projected)
                    at, = trigger_frames(phase, frame, method.frames)
                    events.append((at, phase, AreaEvent(trigger, unit=unit, child=child)))
                    continue
                if unit[2] or unit[3] != "0" or not unit[7]:
                    raise ValueError(f"not a passive visual unit: {key}")
                event = AreaEvent(trigger, unit=unit)
            elif (kind == 10001 and trigger[4] == "7" and (npc_control or npc_source or npc_threat)
                  and method.target_mode == 1 and not method.triggers(10007)):
                event = AreaEvent.ground_segment(trigger, metres_per_yard)
                hits += 1
            elif kind == 10001 and trigger[4] == "5" and all(v in ("", "0") for v in trigger[8:]):
                # HitDetection case 5 never reads radius or direction.
                event = AreaEvent(trigger)
                hits += 1
            elif kind == 10001 and trigger[4] in ("0", "1", "2"):
                bypass = self._area_terrain(trigger, npc_control or npc_source or npc_threat)
                radius, arc = parse_int(trigger[5] or "0"), _hit_arc(trigger)
                # IsDIR3 accepts touching actors before the angle test.
                # A zero-distance locked check still consumes a hit on overlap.
                touching = npc_control and not phase and trigger[4:8] == ("0", "0", "0", "0")
                if not touching and (radius <= 0 or not 0 < arc <= 360):
                    raise ValueError(f"unsupported area geometry: {trigger[0]}")
                event = AreaEvent(trigger, radius * metres_per_yard, arc, rotation=_hit_rotation(trigger),
                                  ignores_terrain=bypass, on_contact=pursuit)
                hits += 1
            else:
                raise UnsupportedAreaEvent(method, trigger)
            for at in trigger_frames(phase, frame, method.frames):
                events.append((at, phase, event))
        if terminal is not None:
            events.append(terminal)
        if any(e.ignores_terrain for _, _, e in events) and any(
                not e.non_contact and not e.ignores_terrain for _, _, e in events):
            raise ValueError(f"mixed terrain checks in one method: {method.key}")
        if dismount:
            probes = [e for _, _, e in events if not e.non_contact]
            if len(probes) != 1 or not probes[0].locked or limit != 1 or repeats != 1:
                raise ValueError(f"unsupported collision redirect: {method.key}")
            events = [(at, phase, replace(e, dismount=True) if e is probes[0] else e)
                      for at, phase, e in events]
        if contact_defense is not None:
            events = [(at, phase, replace(event, contact_defense=contact_defense)
                       if event.trigger[2] == '10001' else event) for at, phase, event in events]
        if contact_threat is not None:
            delta, percentage = contact_threat
            events = [(at, phase, replace(event, contact_threat=delta, threat_percentage=percentage)
                       if event.trigger[2] == "10001" else event) for at, phase, event in events]
        transfer = any(e.trigger[2] == "20026" for _, _, e in events)
        if transfer and (len(events) != 2 or hits or travel or method.row[11:13] != ("1", "1")
                         or any(v not in ("", "0") for v in (*method.row[7:8], *method.row[13:]))):
            raise ValueError(f"unsupported transfer effects: {method.key}")
        if line and travel is None:
            segment = any(e.segment_length for _, _, e in events)
            if line.at_end or any(e.trigger[2] not in ("10001", "10010", "20008", "20026")
                                  and not (e.child or e.projectile or e.dispel and e.trigger[1] == "4"
                                           or npc_threat and npc_source and e.self_state and e.trigger[2] == "20024"
                                           or npc_threat and npc_source and e.unit and not e.unit[2]
                                           and e.unit[3] == '0' and any(t == at and prior.line
                                                                      for t, _, prior in events)
                                           or segment and e.unit and not e.unit[2]) for at, _, e in events):
                raise ValueError("unsupported stationary ground line")
        if not allow_locked and line is None and travel is None and any(e.locked for _, _, e in events):
            raise ValueError("stationary single target requires a contact action")
        reach = parse_int(method.row[10] or "0") * metres_per_yard
        if reach < 0 or limit <= 0 or metres_per_yard <= 0 or (not transfer and hits <= 0) or repeats <= 0:
            raise ValueError(f"unsupported area limits: {method.key}")
        events.sort(key=lambda item: item[:2])
        step = LOGIC_STEP_MS / 1000
        timing = SkillTiming(method.frames * step, tuple(frame * step for frame, _, _ in events))
        return AreaAction(definition.key, slot, method, timing, tuple(event for _, _, event in events),
                          reach, limit, parse_int(method.row[8] or "0"), repeats, travel, line, control,
                          on_break=tuple(on_break), nearby=pursuit is not None)

    def __getitem__(self, identity):
        if identity not in self._definitions:
            table, key = identity
            self._definitions[identity] = SkillDefinition.read(self.manager, table, key)
        return self._definitions[identity]
