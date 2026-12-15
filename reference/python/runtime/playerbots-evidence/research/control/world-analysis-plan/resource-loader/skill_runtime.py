"""Skill execution shared by player, NPC and summon adapters.

Inputs are the method and the two actors at the point of impact. No session,
save, world object or career is required by the calculation.
"""

from collections.abc import Collection
from dataclasses import dataclass
import math
import struct

from resident_world_clock import LOGIC_STEP_MS


def as_f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def method_jump_distance(origin, target, source_size, target_size):
    """GetObjDist stores the horizontal distance and the sum of both sizes as floats."""
    dx = as_f32(as_f32(origin[0]) - as_f32(target[0]))
    dz = as_f32(as_f32(origin[2]) - as_f32(target[2]))
    centre = as_f32(math.sqrt(dx * dx + dz * dz))
    sizes = as_f32(as_f32(source_size) + as_f32(target_size))
    return max(0.0, as_f32(centre - sizes))


def travel_delay(distance, travel_per_step):
    return max(1, int(as_f32(distance) / travel_per_step)) * (LOGIC_STEP_MS / 1000)


@dataclass(frozen=True, slots=True)
class FlightSpec:
    """Straight controller, with optional 10004 target refresh."""
    speed: float
    interval: int | None
    lifetime: int
    redirect_on_arrival: bool
    grounded: bool = False
    saved_refresh: int = 0
    routed: bool = False
    end_on_target: bool = False

    def __post_init__(self):
        if self.end_on_target and self.interval is not None:
            raise ValueError("contact termination requires a fixed flight")
        if self.routed and (self.grounded or self.interval is not None or self.saved_refresh):
            raise ValueError("a fixed route cannot refresh or use ground projection")
        if self.saved_refresh and (self.saved_refresh < 0 or self.grounded or self.interval is not None):
            raise ValueError("a saved-point refresh needs a fixed straight flight")
        if self.grounded and self.interval is not None:
            raise ValueError("ground ray cannot refresh its endpoint")
        if self.interval is None and (self.lifetime <= 0 or self.redirect_on_arrival):
            raise ValueError("fixed flight must have a lifetime and a fixed endpoint")
        if (not math.isfinite(self.speed) or self.speed <= 0 or self.lifetime == 0
                or self.interval is not None and self.interval <= 0):
            raise ValueError("invalid flight speed, interval or lifetime")

    def checkpoints(self, origin, target, interval, *, terminal=False, route=None):
        """Phase 1 checks belong to the moving unit, from creation until arrival."""
        if self.interval is not None or interval <= 0:
            raise ValueError("expected a fixed flight with a positive probe interval")
        if self.routed:
            # Controller 1 uses the navigation path. UpdatePositionWalk
            # spends horizontal distance across edges without resetting age.
            if not route or tuple(route[0]) != tuple(origin) or tuple(route[-1]) != tuple(target):
                raise ValueError("missing fixed flight route")
            edges = []
            length = 0.
            for a, b in zip(route, route[1:]):
                span = as_f32(math.dist(a[::2], b[::2]))
                if span:
                    edges.append((length, span, a, b))
                    length = as_f32(length + span)
            arrival = max(1, math.ceil(as_f32(length / self.speed)))
            end = min(arrival, self.lifetime)
            index = 0

            def along(age):
                nonlocal index
                if not age:
                    return tuple(origin)
                if age >= arrival:
                    return tuple(target)
                distance = as_f32(age * self.speed)
                while index + 1 < len(edges) and distance >= edges[index + 1][0]:
                    index += 1
                start, span, a, b = edges[index]
                ratio = min(1., (distance - start) / span)
                return tuple(as_f32(x + (y - x) * ratio) for x, y in zip(a, b))

            for age in range(0, end + int(end == self.lifetime), interval):
                yield age, along(age)
            if terminal:
                yield end, along(end)
            return
        if self.grounded:
            # Controller 2 uses MovableObject::UpdatePositionWalk. The horizontal
            # path length determines arrival, including on a slope. There is
            # no short final leg like the straight flight controller's.
            length = as_f32(math.dist(origin[::2], target[::2]))
            arrival = max(1, math.ceil(as_f32(length / self.speed)))
            end = min(arrival, self.lifetime)
            def point(age):
                if age >= arrival:
                    return tuple(target)
                fraction = age * self.speed / length if length else 0
                return tuple(a + (b - a) * fraction for a, b in zip(origin, target))
            for age in range(0, end + int(end == self.lifetime), interval):
                yield age, point(age)
            if terminal:
                yield end, point(end)
            return
        flight = self.start(origin, target, epoch=0, frame=0)
        yield 0, flight.position
        while not flight.advance(target):
            if flight.age % interval == 0:
                yield flight.age, flight.position
        # On the expiry frame TimeLogic checks phase 1 before ending the unit.
        if flight.age == self.lifetime and flight.age % interval == 0:
            yield flight.age, flight.position
        if terminal:
            yield flight.age, flight.position

    def start(self, origin, target, *, epoch, frame):
        flight = SkillFlight(self, tuple(map(as_f32, origin)), epoch, frame)
        flight.aim(target)
        return flight


@dataclass(slots=True)
class SkillFlight:
    spec: FlightSpec
    position: tuple
    epoch: float
    frame: int
    age: int = 0
    destination: tuple = ()
    velocity: tuple = ()
    pending: bool = False

    @property
    def due(self):
        return self.epoch + (self.frame + self.age + 1) * (LOGIC_STEP_MS / 1000)

    def steps(self):
        return as_f32(as_f32(math.dist(self.position, self.destination)) / self.spec.speed)

    def aim(self, target):
        self.destination = tuple(map(as_f32, target))
        steps = self.steps()
        if steps < 2:
            self.pending = True
        else:
            self.velocity = tuple(as_f32(as_f32(b - a) / steps)
                                  for a, b in zip(self.position, self.destination))

    def advance(self, target):
        """Run one frame. True releases the terminal check at the current position."""
        self.age += 1
        refresh = self.spec.interval or self.spec.saved_refresh
        if refresh and self.age % refresh == 0 and (not self.pending or self.spec.redirect_on_arrival):
            # ReFindpath uses the unit's copied attack point when one was
            # saved, even if the original target has moved since launch.
            self.aim(self.destination if self.spec.saved_refresh else target)
        if self.age == self.spec.lifetime:
            return True
        if self.pending:
            self.position = self.destination
            return True
        self.position = tuple(as_f32(p + v) for p, v in zip(self.position, self.velocity))
        # IsArrive marks a short remaining leg after MoveStep. Only the
        # next MoveStep snaps the unit to the destination.
        self.pending = self.steps() < 2
        return False


@dataclass(frozen=True, slots=True)
class PursuitSpec:
    """A grounded unit refreshes its route independently of its contact checks."""
    speed: float
    interval: int
    end_on_arrival: bool = False

    def __post_init__(self):
        if not math.isfinite(self.speed) or self.speed <= 0 or self.interval <= 0:
            raise ValueError("invalid pursuit speed or interval")


@dataclass(slots=True)
class SkillPursuit:
    spec: PursuitSpec
    position: tuple
    epoch: float
    frame: int
    age: int = 0
    refresh: int = 0
    destination: tuple | None = None
    arrived: bool = False

    @property
    def due(self):
        age = self.refresh
        if self.spec.end_on_arrival and self.destination is not None:
            remaining = math.dist(self.position[::2], self.destination[::2])
            age = min(age, self.age + max(1, math.ceil(as_f32(remaining / self.spec.speed))))
        return self.epoch + (self.frame + age) * (LOGIC_STEP_MS / 1000)

    def advance(self, at, route):
        """A lost target leaves the last valid route in place, even after arrival."""
        age = round((at - self.epoch) / (LOGIC_STEP_MS / 1000)) - self.frame
        if not self.age <= age <= self.refresh:
            raise ValueError("pursuit skipped a route update")
        if self.destination is not None and age > self.age:
            length = math.dist(self.position[::2], self.destination[::2])
            distance = self.spec.speed * (age - self.age)
            if distance >= length or self.spec.end_on_arrival and as_f32(length / self.spec.speed) <= age - self.age:
                self.position = self.destination
                self.arrived = self.spec.end_on_arrival
            else:
                self.position = tuple(a + (b - a) * (distance / length)
                                      for a, b in zip(self.position, self.destination))
        self.age = age
        if age == self.refresh and not self.arrived:
            destination = route(self.position)
            if destination is not None:
                self.destination = tuple(destination)
            self.refresh += self.spec.interval
        return self.position


@dataclass
class GroundMotion:
    origin: tuple[float, float, float]
    destination: tuple[float, float, float]
    speed: float
    last_update: int
    travelled: float = 0.0
    skill_movement: bool = False

    @staticmethod
    def update_count(now, actor):
        # CServerChaPlayer::Logic advances MovableObjectS on (app_count + AutoID) % 5 == 0.
        tick = round(now * 1_000_000_000) // (LOGIC_STEP_MS * 1_000_000)
        return (tick + actor) // 5

    def advance(self, now, actor):
        due = self.update_count(now, actor)
        if due <= self.last_update:
            return None
        # ResetSpeed multiplies by five once per movement update, not once per tick.
        self.travelled += (due - self.last_update) * self.speed * 5
        self.last_update = due
        x, _, z = self.origin
        tx, _, tz = self.destination
        length = math.hypot(tx - x, tz - z)
        if self.travelled >= length:
            return self.destination
        return tuple(a + (b - a) * (self.travelled / length) for a, b in zip(self.origin, self.destination))


@dataclass
class NpcGroundMotion(GroundMotion):
    """Ordinary NPCs occupy the AutoID % 5 list selected by app_count % 5."""
    mode: int = 1

    @staticmethod
    def update_count(now, actor):
        return GroundMotion.update_count(now, -actor)

    @classmethod
    def start(cls, origin, destination, speed, now, actor, *, skill_movement=False, mode=1):
        return cls(origin, tuple(destination), speed, cls.update_count(now, actor),
                   skill_movement=skill_movement, mode=mode)


def method_random(seed):
    """One RandF after SRandF with the current cast's seed."""
    state = seed ^ 123459876
    value = 16807 * (state % 127773) - 2836 * (state // 127773)
    if value < 0:
        value += 2147483647
    return value ^ 123459876


def trigger_frames(phase, step, lifetime):
    """TimeLogic runs fixed triggers before interval triggers, including age zero."""
    if phase == 0 and 0 <= step <= lifetime:
        return (step,)
    if phase == 1 and step > 0 and lifetime >= 0:
        return tuple(range(0, lifetime + 1, step))
    raise ValueError(f"invalid frame trigger: {phase}, {step}, {lifetime}")


def method_heading(origin, destination):
    """GetDegree uses float deltas, atanf and a 0.05 degree offset before truncation."""
    dx, dz = (as_f32(as_f32(origin[i]) - as_f32(destination[i])) for i in (0, 2))
    pi = 3.141592502593994
    if dz:
        angle = as_f32(math.copysign(pi / 2, dz) - as_f32(math.atan(as_f32(dx / dz))))
    else:
        angle = 0 if dx > 0 else -pi
    return (270 - int((angle + pi) * 360 / (2 * pi) + as_f32(.05))) % 360


def world_heading(origin, destination):
    return (270 + int(math.degrees(math.atan2(origin[2] - destination[2], destination[0] - origin[0])))) % 360


@dataclass(frozen=True, slots=True)
class TargetShift:
    """Destination for an on-hit relocation or a type 3/4 push, in game yards."""
    mode: str
    yards: int = 0
    down_frames: int | None = None  # Type 4 uses 100 if its explicit value is zero.

    def push_posture(self, now, step, metres_per_yard, speed):
        if self.mode != "push" or speed <= 0:
            raise ValueError("invalid push")
        kind = 3 if self.down_frames is None else 4
        return HitPosture.start(kind, self.yards, self.down_frames or 0, now, step,
                                travel_steps=int(self.yards * metres_per_yard / speed))

    def endpoint(self, source, target, yaw, metres_per_yard):
        x, _, z = source
        tx, y, tz = target
        if self.mode == "source":
            return x, y, z
        dx, dz = tx - x, tz - z
        distance = self.yards * metres_per_yard
        if self.mode == "area":
            gap = math.hypot(dx, dz)
            if gap <= distance:
                return target
            return x + dx * distance / gap, y, z + dz * distance / gap
        if self.mode != "push":
            raise ValueError("unknown shift mode")
        if max(abs(dx), abs(dz)) > .01:
            yaw = world_heading(source, target)
        angle = math.radians(yaw - 270)
        return tx + math.cos(angle) * distance, y, tz - math.sin(angle) * distance


@dataclass(frozen=True, slots=True)
class HitPosture:
    """One non-neutral posture with a deadline on the original hit timeline."""
    kind: int
    first: int
    second: int
    until: float

    @classmethod
    def start(cls, kind, first, second, now, step, *, travel_steps=None):
        if first <= 0 or kind not in (1, 3, 4, 5):
            raise ValueError("unsupported initial hit posture")
        if kind == 1:
            duration = first
        else:
            if travel_steps is None or travel_steps < 0:
                raise ValueError("displacement needs a nonnegative duration")
            duration = travel_steps
            if kind in (4, 5) and second <= 0:
                second = 100
        return cls(kind, first, second, now + duration * step)

    def following(self, step):
        if self.kind in (4, 5):
            return HitPosture(1, self.second, 0, self.until + self.second * step)
        if self.kind == 1:
            return HitPosture(2, 30, 0, self.until + 30 * step)
        return None


@dataclass(frozen=True, slots=True)
class SkillTiming:
    """Relative seconds measured from the actual start of one method."""
    duration: float
    releases: tuple[float, ...]
    cost_delay: float = 0

    def __post_init__(self):
        if not self.releases or any(not math.isfinite(t) or t < 0
                                    for t in (self.duration, self.cost_delay, *self.releases)):
            raise ValueError("invalid skill timing")
        if any(a > b for a, b in zip(self.releases, self.releases[1:])):
            raise ValueError("release times must be in method order")

    def start(self, at, *, interval=0):
        # A detached hit may outlive the casting animation. Do not extend
        # the action lock to the last impact or the cooldown.
        return CastTimes(at + self.cost_delay, tuple(at + t for t in self.releases),
                         at + max(self.duration, interval))


@dataclass(frozen=True, slots=True)
class CastTimes:
    cost_at: float
    releases: tuple[float, ...]
    ready_at: float

    def due(self, now, cursor):
        # The caller advances its cursor only after accepting each event.
        if not 0 <= cursor <= len(self.releases):
            raise ValueError("invalid release cursor")
        for index in range(cursor, len(self.releases)):
            if self.releases[index] > now:
                break
            yield index, self.releases[index]


def in_scope_3d(origin, destination, *, yaw, pitch, radius, half_angle, half_height,
                caster_size=0, target_size=0, inner_radius=0, segment_end=None,
                centres_coincide=False):
    """IsScope3D geometry after scene and flight checks, with effective angles.

    centres_coincide refers to the actors, not the swept segment endpoints.
    """
    if not inner_radius and centres_coincide:
        return True
    delta = tuple(b - a for a, b in zip(origin, destination, strict=True))
    dx, dy, dz = delta
    closest = delta
    if segment_end is not None:
        axis = tuple(b - a for a, b in zip(origin, segment_end, strict=True))
        squared = sum(v * v for v in axis)
        if squared:
            t = min(1., max(0., sum(d * v for d, v in zip(delta, axis)) / squared))
            closest = tuple(d - t * v for d, v in zip(delta, axis))
    clearance = as_f32(as_f32(as_f32(math.hypot(*closest)) - caster_size) - target_size)
    if clearance > radius or (inner_radius and clearance < inner_radius):
        return False
    # Project onto the columns of Ogre FromEulerAnglesXYZ(pitch, yaw, 0).
    # Inverse order matters when both pitch and yaw are nonzero.
    p, y = math.radians(pitch), math.radians(yaw)
    cp, sp, cy, sy = math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    local_y = as_f32(cp * dy + sp * dz)
    if abs(local_y) > half_height:
        return False
    level_z = cp * dz - sp * dy
    local_x = as_f32(cy * dx - sy * level_z)
    local_z = as_f32(sy * dx + cy * level_z)
    # Native angleBetween uses local -Z, then truncates degrees to an int.
    length = math.hypot(local_x, local_z)
    cosine = -local_z / length if length else 0.0
    angle = as_f32(math.degrees(math.acos(max(-1.0, min(1.0, cosine)))))
    return int(angle) <= half_angle


def in_arc(origin, destination, yaw, half_angle):
    if half_angle >= 180:
        return True
    heading = world_heading(origin, destination)
    return abs((heading - yaw + 180) % 360 - 180) <= half_angle


def select_combo_slots(kind, weights, draw):
    """Table 501 CombineComboSkill. Return ordered indices, including repeated skills."""
    def roll():
        value = draw(100)
        if not 0 <= value < 100:
            raise ValueError("invalid combo roll")
        return value

    if kind == 1:
        # GetRand100 uses cumulative >= roll. The other modes test > roll.
        value = roll()
        total = 0
        for index, weight in enumerate(weights):
            total += weight
            if total >= value:
                return (index,)
        return ()

    result = []
    if kind in (2, 4):
        for index, weight in enumerate(weights):
            value = roll()
            if kind == 4 and weight < 0:
                if value >= -weight:
                    break
                result.append(index)
            elif value < weight:
                result.append(index)
        return tuple(result)

    if kind not in (3, 5):
        raise ValueError(f"unknown combo selector {kind}")
    value = roll()
    total, selected = 0, False
    for index, weight in enumerate(weights):
        if weight > 100 or weight < -100:
            continue
        if weight < 0:
            if kind != 5:
                raise ValueError("negative weight in ordinary combo")
            # A signed gate uses the current group's sample even if that
            # group already contributed a skill. Success opens a new group.
            if value >= -weight:
                break
            result.append(index)
            value, total, selected = roll(), 0, False
            continue
        if total + weight > 100:
            value, total, selected = roll(), 0, False
        total += weight
        if not selected and value < total:
            result.append(index)
            selected = True
    return tuple(result)


def select_targets(candidates, origin, *, radius, caster_size=0, yaw=0, half_angle=180,
                   limit=None, locked=None, exclude=None, by_id=False, in_range=None,
                   allow_overlap=False, shuffle_seed=None):
    """Select living targets from a caller's visible hostile candidates.

    A lock includes the spawn generation. Range can use the world's native
    ground query instead of a horizontal radius. Results carry the generation
    through to the delayed impact. Type 10 shuffles in scene ID order from
    the actor's seed XOR the trigger ID, before applying the target limit.
    """
    if limit is not None and limit < 0:
        raise ValueError("negative target limit")
    found = []
    for target, obj in candidates:
        if target == exclude or obj.health <= 0:
            continue
        if locked is not None and locked != (target, obj.generation):
            continue
        distance = math.hypot(origin[0] - obj.position[0], origin[2] - obj.position[2])
        if not in_arc(origin, obj.position, yaw, half_angle):
            # Both IsDIR3 and IsScope2D accept overlapping actors before
            # comparing their bearings when there is no inner exclusion.
            if not allow_overlap:
                continue
            if not (in_range(obj, 0) if in_range else distance <= caster_size + obj.size):
                continue
        if in_range is not None:
            if not in_range(obj, radius):
                continue
        elif distance > radius + caster_size + obj.size:
            continue
        order = getattr(obj, "auto_id", target) if by_id or shuffle_seed is not None else distance
        found.append((order, target, obj.generation))
    found.sort()
    if shuffle_seed is not None:
        for i in range(len(found)):
            shuffle_seed = method_random(shuffle_seed)
            j = i + shuffle_seed % (len(found) - i)
            found[i], found[j] = found[j], found[i]
    return [(target, generation) for _, target, generation in found[:limit]]


@dataclass(frozen=True, slots=True)
class DamagePart:
    power: int
    base: int
    percent: int
    defense: int
    level_factor: int
    critical_chance: int
    scaling: int = 100


@dataclass(frozen=True, slots=True, kw_only=True)
class SkillHit:
    level: int
    luck: int
    physical: DamagePart | None = None
    spell: DamagePart | None = None
    flat: int = 0
    attacking: Collection[int] = ()
    defending: Collection[int] = ()
    critical_resist: int = 0
    method: tuple[int, int, int] = (0, 0, 0)
    output_bonus: int = 0

    def _adjust_reduction(self, amount, part, bonus, physical):
        # GetCalData applies attribute 39 to the integer reduction rate,
        # after the defense curve and before the damage roll is rounded.
        numerator, offset = (11000, 100) if physical else (10000, 20)
        rate = part.defense * numerator // (part.defense + self.level * part.level_factor + offset)
        adjusted = int(rate * as_f32(1 + bonus / 10000))
        return amount * max(0, 10000 - adjusted) // 10000

    def resolve(self, combat, critical, *, channels=(True, True), reduction_bonus=0):
        """Roll each channel before immunity and apply the combined output modifier.

        Return None for a rejected impact. A valid zero is still a contact.

        The caller retains the roll across retries and owns block, shield,
        health, packets and death. A retry must not commit any of these twice.
        """
        if critical is not None:
            critical.landed = False
        if channels is None:
            return None
        total = self.flat
        if self.physical is not None:
            p = self.physical
            value = combat.physical_noncritical(p.power, self.luck, p.base, p.percent,
                                                0 if reduction_bonus else p.defense, self.level, p.level_factor)
            if reduction_bonus:
                value = self._adjust_reduction(value, p, reduction_bonus, True)
            amount = self._critical(combat, critical, value, 17, p.critical_chance)
            if channels[0]:
                total += amount
        if self.spell is not None:
            s = self.spell
            value = combat.spell_noncritical(s.power, s.scaling, s.base, self.luck, s.percent,
                                             0 if reduction_bonus else s.defense, self.level, s.level_factor)
            if reduction_bonus:
                value = self._adjust_reduction(value, s, reduction_bonus, False)
            amount = self._critical(combat, critical, value, 18, s.critical_chance)
            if channels[1]:
                total += amount
        if (self.physical or self.spell) and not self.flat and not (
                self.physical and channels[0] or self.spell and channels[1]):
            return None
        return total * (10000 + self.output_bonus) // 10000

    def _critical(self, combat, critical, value, stat, chance):
        if critical is None:
            return value
        return critical.resolve(combat, value, stat, chance, self.attacking, self.method,
                                resistance=self.critical_resist, defending=self.defending)
