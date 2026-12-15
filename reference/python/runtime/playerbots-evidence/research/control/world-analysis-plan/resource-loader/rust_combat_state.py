"""Combat rules ABI. Keep a Python path for source-only distributions."""
import ctypes as ct
import heapq
from pathlib import Path
import sys


class _Impact(ct.Structure):
    _fields_ = [('at', ct.c_double), ('target', ct.c_int64), ('skill', ct.c_int64),
                ('generation', ct.c_int64), ('token', ct.c_uint64)]


def _load():
    name = {'win32': 'combat_state.dll', 'darwin': 'libcombat_state.dylib'}.get(sys.platform, 'libcombat_state.so')
    parent = Path(__file__).resolve().parent
    if parent.suffix == '.pyz':
        path = parent.parent / name
    else:
        path = parent.parent / 'source-server' / 'target' / 'release' / name
    if not path.is_file():
        return None
    lib = ct.CDLL(str(path))
    lib.combat_serial_v1.argtypes = [ct.c_uint8, ct.c_uint64, ct.c_uint64]
    lib.combat_serial_v1.restype = ct.c_uint8
    lib.combat_change_v1.argtypes = [ct.c_int64, ct.c_int64, ct.c_bool, ct.c_bool, ct.c_bool, ct.c_size_t]
    lib.combat_change_v1.restype = ct.c_int64
    lib.combat_select_v1.argtypes = [ct.POINTER(ct.c_int64), ct.c_size_t, ct.c_size_t, ct.c_double, ct.c_double]
    lib.combat_select_v1.restype = ct.c_ssize_t
    lib.combat_finish_v1.argtypes = [ct.c_double, ct.c_bool] + [ct.c_double] * 5
    lib.combat_finish_v1.restype = ct.c_double
    lib.combat_field_v1.argtypes = [ct.POINTER(ct.c_double), ct.c_size_t] + [ct.c_double] * 3
    lib.combat_field_v1.restype = ct.c_ssize_t
    lib.combat_heap_v1.argtypes = [ct.POINTER(_Impact), ct.c_size_t, ct.c_bool]
    lib.combat_heap_v1.restype = ct.c_bool
    return lib


_native = _load()


class ImpactQueue:
    """Keep Python payloads alive while Rust reorders their numeric keys."""
    def __init__(self):
        self._heap = _native.combat_heap_v1 if _native else None
        self.clear()

    def clear(self):
        self._keys = ()
        self._items = {} if self._heap else []
        self._token = 0

    def __len__(self):
        return len(self._items)

    def __getitem__(self, index):
        if not self._heap:
            return self._items[index]
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self._items[self._keys[index].token]

    def __eq__(self, other):
        if isinstance(other, (list, ImpactQueue)):
            return list(self) == list(other)
        return NotImplemented

    def append(self, hit):
        if not self._heap:
            heapq.heappush(self._items, hit)
            return
        n = len(self)
        if n == len(self._keys):
            keys = (_Impact * max(4, 2 * n))()
            if n:
                ct.memmove(keys, self._keys, ct.sizeof(self._keys))
            self._keys = keys
        self._keys[n] = _Impact(hit.at, hit.target, hit.skill_id, hit.generation, self._token)
        if not self._heap(self._keys, n + 1, False):
            raise ValueError('invalid impact insertion')
        self._items[self._token] = hit
        self._token += 1

    def pop_first(self):
        if not self._heap:
            return heapq.heappop(self._items)
        if not self:
            raise IndexError('empty impact queue')
        token = self._keys[0].token
        if not self._heap(self._keys, len(self), True):
            raise ValueError('invalid impact removal')
        return self._items.pop(token)


def next_field(fields, now, before, epsilon):
    times = [effect.due for effect in fields]
    if not times:
        raise ValueError('empty field schedule')
    if _native:
        # NaN disables the exclusive comparison when there is no script handoff.
        limit = float('nan') if before is None else before
        result = _native.combat_field_v1((ct.c_double * len(times))(*times), len(times), now, limit, epsilon)
        index = result if result >= 0 else ~result
        return index, times[index], result >= 0
    index = min(range(len(times)), key=times.__getitem__)
    due = times[index]
    waiting = due > now + epsilon or (before is not None and due + epsilon >= before)
    return index, due, not waiting


def next_serial(cursor, occupied):
    """Return (updated cursor, allocated slot). A full lap from zero ends at 100."""
    if _native:
        bits = 0
        for slot in occupied:
            if slot and 1 <= slot <= 100:
                bits |= 1 << (slot - 1)
        chosen = _native.combat_serial_v1(cursor % 100, bits & ((1 << 64) - 1), bits >> 64)
        return (chosen, chosen) if chosen else ((cursor - 1) % 100 + 1, None)
    for _ in range(100):
        cursor = cursor % 100 + 1
        if cursor not in occupied:
            return cursor, cursor
    return cursor, None


def _change(current, delta, percentage, exists, scene, count):
    # Preserve Python integer semantics beyond the signed ABI range.
    if _native and current.bit_length() <= 62 and delta.bit_length() <= 62:
        return _native.combat_change_v1(current, delta, percentage, exists, scene, count)
    if not exists and (percentage or not scene or count >= 25):
        return 0
    if percentage:
        product = (current * delta + (1 << 31)) % (1 << 32) - (1 << 31)
        delta = (abs(product) // 100) * (-1 if product < 0 else 1)
    return max(1, current + delta)


def percentage_hate(current, percent):
    return _change(current, percent, True, True, False, 0)


def change_threat(targets, key, delta, percentage, scene_players):
    updated = _change(targets.get(key, 0), delta, percentage, key in targets, scene_players, len(targets))
    if updated:
        targets[key] = updated


def select_threat(targets, taunt, effect, now):
    """Return the target and whether the taunt lock is still active."""
    if _native and targets and all(value.bit_length() <= 63 for value in targets.values()):
        keys = tuple(targets)
        scores = (ct.c_int64 * len(keys))(*targets.values())
        lock = keys.index(taunt) if effect and taunt in targets else len(keys)
        index = _native.combat_select_v1(scores, len(keys), lock, effect[1] if effect else 0, now)
        if index == -1:
            return taunt, True
        if index < 0:
            raise ValueError('invalid threat table')
        return keys[index], False
    if taunt in targets and effect and effect[1] > now:
        return taunt, True
    return max(targets, key=targets.get), False


def finish_at(now, contact_end, start, recovery, skip, impact):
    if contact_end is None and not recovery and impact is None:
        return None
    if _native:
        return _native.combat_finish_v1(now, contact_end is not None, contact_end or 0, start,
                                        recovery or 0, skip, impact or 0)
    if contact_end is not None:
        return max(now, contact_end)
    return max(now, start + recovery - skip) if recovery else impact
