"""Derive the startup scene-area lists without mutating the archival tables."""

from collections import defaultdict
from dataclasses import dataclass
from types import MappingProxyType

from read_table import parse_int
from table_loader import Row

SCENE_TABLE = 123
AREA_TABLE = 121


def _ids(row, column):
    raw = row.cells[column] if column < len(row.cells) else ""
    return tuple(parse_int(token) for token in raw.split("*")) if raw else ()


@dataclass(frozen=True)
class SceneAreas:
    scene_id: int
    scene_row: Row
    original_ids: tuple[int, ...] | None
    effective_ids: tuple[int, ...]
    derived: bool
    registered: tuple[tuple[int, Row], ...]
    missing: tuple[int, ...]

    @property
    def changed(self):
        return self.effective_ids != self.original_ids if self.original_ids is not None else None

    def summary(self):
        return {"original_count": len(self.original_ids) if self.original_ids is not None else None,
                "effective_count": len(self.effective_ids),
                "registered_count": len(self.registered), "missing_count": len(self.missing),
                "source": "area_table" if self.derived else "scene_table",
                "changed": self.changed}

    def detail(self):
        return {**self.summary(), "scene_id": self.scene_id,
                "scene_row": {"path": self.scene_row.path, "line": self.scene_row.line,
                              "raw": self.scene_row.cells[2] if len(self.scene_row.cells) > 2 else None},
                "original_ids": self.original_ids, "effective_ids": self.effective_ids,
                "registered": [{"area_id": area_id, "path": row.path, "line": row.line,
                                "alias": row.cells[2] if len(row.cells) > 2 else None}
                               for area_id, row in self.registered],
                "missing_area_ids": self.missing}


@dataclass(frozen=True)
class SceneAreaIndex:
    scenes: MappingProxyType
    invalid_owners: int
    invalid_original: int
    ambiguous_scene_ids: tuple[int, ...]
    sources: tuple[dict, ...]
    valid_schema: bool
    missing_members: tuple[str, ...]

    @classmethod
    def from_tables(cls, scenes, areas, missing_members=()):
        valid_schema = (scenes.registration.key_column == areas.registration.key_column == 1
                        and scenes.type_code(2) == areas.type_code(16) == 4)
        owners = defaultdict(list)
        result = {}
        invalid_owners = invalid_original = 0
        if valid_schema:
            for row in areas.records:
                try:
                    area_id = parse_int(row.cells[1])
                    scene_ids = _ids(row, 16)
                except (IndexError, ValueError):
                    invalid_owners += 1
                    continue
                for scene_id in dict.fromkeys(scene_ids):
                    owners[scene_id].append(area_id)
            for scene_id, scene_row in scenes.by_key.items():
                if scene_id in scenes.ambiguous:
                    continue
                try:
                    original = _ids(scene_row, 2)
                except ValueError:
                    original = None
                    invalid_original += 1
                derived = owners.get(scene_id)
                effective = tuple(derived) if derived else original or ()
                # The archived ID range uses the primary row index whose slot is last-written.
                registered, missing = [], []
                for area_id in effective:
                    row = areas.by_key.get(area_id)
                    if row is None:
                        missing.append(area_id)
                    else:
                        registered.append((area_id, row))
                result[scene_id] = SceneAreas(scene_id, scene_row, original, effective, bool(derived),
                                              tuple(registered), tuple(missing))
        return cls(MappingProxyType(result), invalid_owners, invalid_original,
                   tuple(sorted(scenes.ambiguous)), (*scenes.members, *areas.members), valid_schema,
                   tuple(missing_members))

    def summary(self):
        status = "loaded" if self.valid_schema else "incompatible_schema"
        if self.valid_schema and (self.invalid_owners or self.invalid_original or
                                  self.ambiguous_scene_ids or self.missing_members):
            status = "partial"
        return {"status": status, "scenes": len(self.scenes),
                "derived_scenes": sum(scene.derived for scene in self.scenes.values()),
                "changed_scenes": sum(scene.changed is True for scene in self.scenes.values()),
                "effective_references": sum(len(scene.effective_ids) for scene in self.scenes.values()),
                "missing_references": sum(len(scene.missing) for scene in self.scenes.values()),
                "invalid_owner_rows": self.invalid_owners, "invalid_original_rows": self.invalid_original,
                "ambiguous_scene_ids": self.ambiguous_scene_ids, "sources": self.sources,
                "missing_members": self.missing_members}
