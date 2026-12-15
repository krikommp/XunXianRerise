"""Server-owned ride seats, locked attacks and area contacts. Never infer ownership from the task."""
from dataclasses import dataclass, replace

from method_groups import GROUP_TABLES
from read_table import parse_int, typed_value
from resident_world_clock import LOGIC_STEP_MS
from skill_catalog import AreaAction, ContactAction, MethodJump, ProjectileAction, first_packet_seed


@dataclass(frozen=True, slots=True)
class RideSeat:
    """One attachment lifetime. Slot zero is the mount, one is the driver."""
    ride: int
    car_actor: int
    seat: int
    allowed: frozenset[int]
    fixed: tuple[int, ...]
    studied: frozenset[int] | None
    pet_slots: tuple[tuple[int, int], ...] | None
    dismount_on_hit: bool

    @classmethod
    def attach(cls, manager, ride, car_actor, seat, *, pet_slots=None, studied=()):
        row = manager.table(85).row(ride).cells
        if not 0 < car_actor <= 65535 or not 1 <= seat <= int(row[6] or 0):
            raise ValueError("missing mount or invalid seat")
        connection = int(row[4] or 0)
        if seat > 1:
            # CRideBase::AddPassenger repeats the last passenger link for larger rides.
            links = typed_value(row[5], 4) if row[5] else ()
            connection = links[min(seat - 2, len(links) - 1)] if links else 0
        if not connection:
            raise ValueError("missing ride connection")
        link = manager.table(84).row(connection).cells
        allowed = frozenset(typed_value(link[18], 4)) if link[18] else frozenset()
        if pet_slots is not None:
            # SPetUnit indexes 10..14. An unlearned first occurrence is decisive.
            pet_slots = tuple((key, rank) for key, rank in pet_slots)
            if len(pet_slots) > 5 or any(not 0 <= key <= 65535 or not 0 <= rank <= 255
                                         for key, rank in pet_slots):
                raise ValueError("invalid car skill slots")
        fixed = []
        for i, value in enumerate(row[16:26]):
            if not value and i:
                break
            if int(value or 0):
                fixed.append(parse_int(value))
        return cls(ride, car_actor, seat, allowed, tuple(fixed),
                   frozenset(studied) if int(row[36] or 0) else None, pet_slots, row[8] == "1")

    @classmethod
    def for_pet(cls, manager, template, car_actor, slots, *, seat=1):
        ride = parse_int(manager.table(301).row(template).cells[6])
        return cls.attach(manager, ride, car_actor, seat, pet_slots=slots)

    def check(self, key, role, ride_owned):
        if role <= 9:
            return 0 if not role or role in self.allowed else 0x1B5
        if role > 18 or self.seat != role - 9:
            return 0x37B
        if ride_owned:
            if self.studied is not None:
                return 0 if key in self.studied else 1
            return 0 if key in self.fixed else 0x37B
        if self.pet_slots is None:
            return 0x37A
        return 0 if next((rank for skill, rank in self.pet_slots if skill == key), 0) else 0x37B


@dataclass(frozen=True, slots=True)
class RideContact:
    """The original caster owns damage even when 10012 changes unit attachment."""
    action: ContactAction | ProjectileAction | AreaAction
    repeat: bool
    repeat_range: float | None

    @property
    def car_source(self):
        return self.action.method.car_source

    @staticmethod
    def _check_hit(action):
        method = action.method
        row = method.row
        if (method.target_mode != 1 or not method.allows_hostile(player=False)
                or method.frames <= 0 or not action.timing.releases or action.timing.releases[-1] > action.timing.duration
                or row[16] not in ("", "0", "3", "4")
                or (row[16] not in ("3", "4") and row[17] not in ("", "0"))
                or (row[16] != "4" and row[18] not in ("", "0"))
                or any(v not in ("", "0") for v in (row[7], *row[19:31], *row[35:45], row[46], *row[49:]))
                or not all((v or "0").isdecimal() for v in (row[45], row[47], row[48]))
                or not any(method.damage_terms())):
            raise ValueError("unsupported ride damage channels")
        method.target_shift()  # Validate any push before publishing the skill.

    @classmethod
    def sweep(cls, catalog, definition, metres_per_yard):
        method, = definition.methods
        method = method.bind_entry_source()
        server = [e for e in method.events if not 30000 <= int(e[2]) < 40000]
        # Do not flatten a charge, state, jump or unit into a sweep.
        if (not server or any(e[2] != "10001" or e[4] != "1" for e in server)
                or method.row[9] not in ("", "0")):
            raise ValueError("unsupported ride sweep")
        isolated = catalog.with_definition(replace(definition, methods=(method,)))
        action = isolated.area(definition.table, definition.key, metres_per_yard)
        cls._check_hit(action)
        return cls(action, False, None)

    @classmethod
    def read(cls, manager, definition, metres_per_yard, *, slot=None):
        slot = definition.resolve_slot(slot)
        method = definition.methods[slot].bind_entry_source()
        jumps = method.triggers(10006)
        launches = method.triggers(20018)
        if len(jumps) > 1:
            raise ValueError("multiple repeat changes")
        repeat_range = None
        if jumps:
            jump, = jumps
            if (jump[1] not in ("3", "4") or jump[3] not in ("", "0") or jump[6] != "1"
                    or int(jump[7] or 0) != definition.key or any(v not in ("", "0") for v in jump[8:])):
                raise ValueError("not an exit request for this skill")
            if jump[4] == "7" and int(jump[5] or 0) > 0:
                repeat_range = int(jump[5]) * metres_per_yard
            elif jump[4] not in ("", "0") or jump[5] not in ("", "0"):
                raise ValueError("unsupported repeat condition")
        # Only the events consumed here can be removed before contact validation.
        direct = replace(method, events=tuple(e for e in method.events if e[2] != "10006"))
        if launches:
            action = ProjectileAction.read(manager, definition.key, slot, direct, metres_per_yard)
            if not action.follows_target:
                raise ValueError("ride projectile requires a target-bound probe")
        else:
            action = replace(definition, methods=(direct,)).contact(metres_per_yard)
        cls._check_hit(action)
        return cls(replace(action, slot=slot), bool(jumps), repeat_range)


@dataclass(frozen=True, slots=True)
class RideBranch:
    """An entry roll followed by two direct methods with matching hit rules."""
    jump: MethodJump
    windup: float
    reach: float
    first: RideContact
    last: RideContact

    @classmethod
    def read(cls, manager, definition, metres_per_yard):
        entry, _, _ = definition.methods
        event, = entry.events
        if (entry.frames <= 0 or event[2] != "10006" or int(event[1] or 0)
                or entry.row[11] != "1" or any(v not in ("", "0") for v in entry.row[16:])):
            raise ValueError("unsupported selector method")
        jump = MethodJump.read(manager, definition, 0, event)
        if jump.condition != 6 or jump.destination != 2 or not 0 < jump.value < 100:
            raise ValueError("unsupported ride selector")
        first, last = (RideContact.read(manager, definition, metres_per_yard, slot=i) for i in (1, 2))
        if any(isinstance(c.action, ProjectileAction) for c in (first, last)):
            raise ValueError("unsupported delayed branch")
        # TestUseSkill checks the selector's range. The chosen method supplies
        # the physical percentage, while both contacts must share the other rules.
        def hit_rules(contact):
            action = contact.action
            row = action.method.row
            return (action.radius, action.arc, row[11:32], row[33:47], row[48:], contact.car_source,
                    contact.repeat, contact.repeat_range)
        reach = int(entry.row[10] or 0) * metres_per_yard
        if reach <= 0 or not first.repeat or hit_rules(first) != hit_rules(last):
            raise ValueError("incompatible ride methods")
        return cls(jump, entry.frames * LOGIC_STEP_MS / 1000, reach, first, last)

    def start(self, seed, fresh, now):
        # An entry jump consumes one task tick. Its packet belongs to the
        # destination's UseSkill call, after the transient jump bit was cleared.
        if self.jump.matches(now, {}, {}, False, seed):
            return self.last.action, now + LOGIC_STEP_MS / 1000, fresh
        return self.first.action, now + self.windup, first_packet_seed((self.jump,), seed, fresh)


def compile_ride_skills(combat):
    """Keep unsupported actions out of the cast list, even for a valid mounted seat."""
    from combat_effects import cast_state_groups
    from trial_combat import TrialSkill

    combat.skill_seats = {}
    combat.ride_contacts = {}
    combat.ride_branches = {}
    learnable = combat.manager.table(304).by_key
    costs = combat.manager.table(209)
    ranked = costs.by_key
    for table in GROUP_TABLES:
        for record in combat.manager.table(table).records:
            group = record.cells
            if not group[1].isdigit() or not (group[8] or "0").lstrip("-").isdigit():
                continue
            key, role = int(group[1]), int(group[8] or 0)
            if role <= 9:
                if key in combat.skills:
                    combat.skill_seats[key] = role, False
                continue
            owned = bool(int(group[5] or 0) & 64)
            combat.skill_seats[key] = role, owned
            if key in combat.skills or not owned and key not in learnable:
                continue
            definition = combat.definitions[table, key]
            if len(definition.methods) not in (1, 3) or key not in ranked or key in costs.ambiguous:
                continue
            ranks = costs.row(key).cells
            if any(v not in ("", "0") for v in ranks[7:]):
                continue
            branch = None
            try:
                if len(definition.methods) == 3:
                    branch = RideBranch.read(combat.manager, definition, combat.metres_per_yard)
                    contact = branch.first
                    combat.ride_branches[key] = branch
                elif any(e[4] == "1" for e in definition.methods[0].triggers(10001)):
                    contact = RideContact.sweep(combat.definitions, definition, combat.metres_per_yard)
                else:
                    contact = RideContact.read(combat.manager, definition, combat.metres_per_yard)
            except ValueError:
                continue
            action = contact.action
            delayed = isinstance(action, ProjectileAction)
            direct = isinstance(action, ContactAction)
            if isinstance(action, AreaAction):
                combat.player_areas[key] = action
            row = action.method.row
            windup = branch.windup if branch else 0
            combat.ride_contacts[key] = contact
            combat.cast_exceptions[key] = cast_state_groups(combat.manager, group[7])
            combat.cast_forbidden[key] = cast_state_groups(combat.manager, group[13])
            combat.skills[key] = TrialSkill(
                branch.reach if branch else action.reach, int(group[20] or 0), int(group[21] or 0),
                int(row[31] or 0), 0, 0,
                0, windup + action.timing.releases[0], action.travel_per_step if delayed else 0,
                repeat_delay=windup + action.timing.duration, contact_reach=action.radius if direct else None,
                contact_arc=action.arc if direct else 180,
                physical_percent=int(row[32] or 0), spell_percent=int(row[34] or 0),
                spell_scaling=int(ranks[2] or 0), spell_base=int(row[33] or 0),
                threat=int(row[45] or 0), target_shift=action.method.target_shift())
            combat.motion_methods[key] = tuple((m.frames, int(m.row[8] or 0)) for m in definition.methods)
            for slot, method in enumerate(definition.methods):
                if int(method.row[48] or 0):
                    combat.critical_methods[key, slot] = (int(method.row[48]), 0, 0)


def ride_rejection(combat, seat, key):
    role, owned = getattr(combat, "skill_seats", {}).get(key, (0, False))
    if seat is None:
        return 0x37A if role > 9 else 0
    return seat.check(key, role, owned)
