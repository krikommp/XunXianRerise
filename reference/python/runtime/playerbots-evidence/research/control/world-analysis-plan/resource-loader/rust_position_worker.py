"""Loopback gateway adapter for the Rust location journal."""

from dataclasses import dataclass
import math
from queue import Empty, SimpleQueue
import struct
import subprocess
from threading import Thread


class PositionWorkerError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PositionCheckpoint:
    generation: int
    revision: int
    xyz: tuple[float, float, float]


class RustPositionWorker:
    def __init__(self, executable, journal, *, timeout=5.0, radius=16):
        self.timeout = timeout
        self.replies = SimpleQueue()
        self.process = subprocess.Popen(
            [str(executable.resolve()), str(journal.resolve()), str(radius)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.reader = Thread(target=self._read_replies, daemon=True)
        self.reader.start()
        try:
            if self._receive() != b"READY 1":
                raise PositionWorkerError("invalid worker startup")
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        if not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdout.close()

    def _read_replies(self):
        try:
            while message := self.process.stdout.readline(1025):
                if len(message) > 1024 or not message.endswith(b"\n"):
                    break
                self.replies.put(message.rstrip(b"\r\n"))
        finally:
            self.replies.put(None)

    def _receive(self):
        try:
            message = self.replies.get(timeout=self.timeout)
        except Empty:
            self.close()
            raise PositionWorkerError("worker timeout") from None
        if message is None:
            raise PositionWorkerError("worker closed")
        return message

    def _request(self, *fields):
        request = (" ".join(map(str, fields)) + "\n").encode("ascii")
        try:
            self.process.stdin.write(request)
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise PositionWorkerError("worker closed") from None
        response = self._receive()
        if response == b"OK":
            return []
        if response.startswith(b"OK "):
            return response[3:].split()
        if response.startswith(b"ERR "):
            raise PositionWorkerError(response[4:].decode("ascii", errors="replace"))
        raise PositionWorkerError("invalid worker response")

    @staticmethod
    def _checkpoint(header, xyz):
        try:
            generation, revision = map(int, header)
            values = struct.unpack("<3f", struct.pack("<3f", *map(float, xyz)))
        except (ValueError, OverflowError, struct.error):
            raise PositionWorkerError("invalid location response") from None
        if generation < 0 or revision < 0 or not all(map(math.isfinite, values)):
            raise PositionWorkerError("invalid location response")
        return PositionCheckpoint(generation, revision, values)

    def candidate(self, character, account, fallback_xyz):
        try:
            fields = self._request("position3", character, account)
        except PositionWorkerError as error:
            if error.code != "world:UnknownCharacter":
                raise
            self._request("create-positioned", character, account, *fallback_xyz)
            fields = self._request("position3", character, account)
        return self._checkpoint(fields[:2], fields[2:])

    def enter(self, character, account, candidate):
        response = self._request("enter", character, account, candidate.generation)
        if response != [str(candidate.generation + 1).encode("ascii")]:
            raise PositionWorkerError("invalid entry response")
        return PositionCheckpoint(candidate.generation + 1, candidate.revision, candidate.xyz)

    def move(self, character, current, target):
        fields = self._request("move3", character, current.generation, current.revision,
                               current.revision + 1, *target)
        result = self._checkpoint([current.generation, *fields[:1]], fields[1:])
        if result.revision != current.revision + 1:
            raise PositionWorkerError("unexpected movement revision")
        return result

    def leave(self, character, current):
        self._request("leave", character, current.generation)

    def expression_viewers(self, character, current, action):
        fields = self._request("expression", character, current.generation, action)
        try:
            actor, returned_action, *viewers = map(int, fields)
        except ValueError:
            raise PositionWorkerError("invalid expression response") from None
        if actor != character or returned_action != action or character not in viewers:
            raise PositionWorkerError("invalid expression response")
        return frozenset(viewers)

    def fight_hit(self, character, current, target, generation, survived):
        if self._request("fight-hit", character, current.generation, target, generation, int(survived)):
            raise PositionWorkerError("invalid fight hit response")

    def settle_fight(self, character, current):
        fields = self._request("settle-fight", character, current.generation)
        if fields not in ([b"0"], [b"1"]):
            raise PositionWorkerError("invalid fight status response")
        return fields == [b"1"]

    def ground_cast(self, origin, target, caster_radius, target_radius, reach, speed):
        fields = self._request("ground-cast", origin[0], origin[2], target[0], target[2],
                               caster_radius, target_radius, reach, speed)
        try:
            in_range, steps = map(int, fields)
        except ValueError:
            raise PositionWorkerError("invalid ground cast response") from None
        if in_range not in (0, 1) or (speed == 0 and steps != 0) or (speed > 0 and steps < 1):
            raise PositionWorkerError("invalid ground cast response")
        return bool(in_range), steps

    def physical_noncritical(self, power, luck, base, percent, defense, level, level_factor):
        return self._damage("physical-noncritical", power, luck, base, percent, defense, level, level_factor)

    def spell_noncritical(self, effect, scaling, base, luck, percent, resistance, level, level_factor):
        return self._damage("spell-noncritical", effect, scaling, base, luck, percent, resistance, level, level_factor)

    def _damage(self, command, *args):
        fields = self._request(command, *args)
        try:
            damage, = map(int, fields)
        except ValueError:
            raise PositionWorkerError(f"invalid {command} response") from None
        if not 0 <= damage <= 0xFFFFFFFF:
            raise PositionWorkerError(f"invalid {command} response")
        return damage

    def cast_method_jump(self, seed, chance):
        fields = self._request("cast-method-jump", seed, chance)
        if fields not in ([b"0"], [b"1"]):
            raise PositionWorkerError("invalid cast method response")
        return fields == [b"1"]

    def prepare_experience_item(self, current, grant, grant_limit, level_threshold, count, retain):
        fields = self._request("prepare-experience-item", current, grant, grant_limit, level_threshold,
                               count, int(retain))
        if fields == [b"none"]:
            return None
        try:
            experience, remaining = map(int, fields)
        except ValueError:
            raise PositionWorkerError("invalid experience item response") from None
        if not current < experience < level_threshold or remaining != count - int(not retain):
            raise PositionWorkerError("invalid experience item response")
        return experience, remaining
