"""Independent, in-memory test double for the proposed scene lifecycle interface."""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Literal, Protocol


@dataclass(frozen=True)
class Handle:
    identity: str
    generation: int


@dataclass(frozen=True)
class SceneInstance:
    scene_id: int
    instance_id: str


@dataclass(frozen=True)
class Placement:
    scene: SceneInstance
    xyz: tuple[float, float, float]
    business_area_id: int | None = None
    navigation_node_id: int | None = None


@dataclass(frozen=True)
class Actor:
    handle: Handle
    placement: Placement | None = None


class LifecycleError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class LifecyclePort(Protocol):
    """Suggested typed boundary for a synchronous synthetic-state consumer."""

    def create(self, identity: str) -> Handle: ...
    def get(self, handle: Handle) -> Actor: ...
    def enter(self, handle: Handle, placement: Placement) -> Actor: ...
    def members(self, scene: SceneInstance) -> tuple[Handle, ...]: ...
    def remove(self, handle: Handle) -> Literal["removed", "already_removed"]: ...


def _valid_identity(value):
    return type(value) is str and bool(value.strip())


class SyntheticLifecycle:
    """Canonical actor records. Scene members are derived from placement."""

    def __init__(self, ready_instances: Iterable[SceneInstance], *,
                 generation_watermarks: Mapping[str, int] | None = None) -> None:
        watermarks = {} if generation_watermarks is None else dict(generation_watermarks)
        if any(not _valid_identity(identity) or type(generation) is not int or generation < 1
               for identity, generation in watermarks.items()):
            raise LifecycleError("invalid_generation_watermark")
        self._ready = frozenset(ready_instances)
        self._generation = watermarks
        self._live: dict[str, Actor] = {}

    def generation_records(self) -> tuple[tuple[str, int, Actor | None], ...]:
        """Return each known identity, its generation watermark, and any live actor."""
        return tuple((identity, generation, self._live.get(identity))
                     for identity, generation in self._generation.items())

    def create(self, identity):
        if not _valid_identity(identity):
            raise LifecycleError("invalid_identity")
        actor = self._live.get(identity)
        if actor is not None:
            return actor.handle
        handle = Handle(identity, self._generation.get(identity, 0) + 1)
        self._generation[identity] = handle.generation
        self._live[identity] = Actor(handle)
        return handle

    def _matching_actor(self, handle):
        if (type(handle) is not Handle or not _valid_identity(handle.identity)
                or type(handle.generation) is not int or handle.generation < 1):
            raise LifecycleError("invalid_handle")
        generation = self._generation.get(handle.identity)
        if generation is None:
            raise LifecycleError("unknown_identity")
        if handle.generation < generation:
            raise LifecycleError("stale_generation")
        if handle.generation > generation:
            raise LifecycleError("unknown_generation")
        return self._live.get(handle.identity)

    def get(self, handle):
        actor = self._matching_actor(handle)
        if actor is None:
            raise LifecycleError("actor_removed")
        return actor

    def _require_ready(self, scene):
        if (type(scene) is not SceneInstance or type(scene.scene_id) is not int
                or not _valid_identity(scene.instance_id) or scene not in self._ready):
            raise LifecycleError("scene_not_ready")

    def enter(self, handle, placement):
        actor = self.get(handle)
        if type(placement) is not Placement:
            raise LifecycleError("invalid_placement")
        self._require_ready(placement.scene)
        if (type(placement.xyz) is not tuple or len(placement.xyz) != 3
                or any(not (type(value) is int or (type(value) is float and math.isfinite(value)))
                       for value in placement.xyz)):
            raise LifecycleError("invalid_position")
        if any(value is not None and type(value) is not int
               for value in (placement.business_area_id, placement.navigation_node_id)):
            raise LifecycleError("invalid_placement")
        if actor.placement == placement:
            return actor
        if actor.placement is not None:
            raise LifecycleError("already_entered")
        updated = replace(actor, placement=placement)
        self._live[handle.identity] = updated
        return updated

    def members(self, scene):
        self._require_ready(scene)
        return tuple(actor.handle for actor in self._live.values()
                     if actor.placement is not None and actor.placement.scene == scene)

    def remove(self, handle):
        if self._matching_actor(handle) is None:
            return "already_removed"
        del self._live[handle.identity]
        return "removed"
