"""Read the static table-308 workshop scan and actor ordinal ranges."""

from dataclasses import dataclass
from types import MappingProxyType

from read_table import parse_int
from table_loader import Row

PET_WORKSHOP_TABLE = 308
ACTOR_COUNT_COLUMN = 18


@dataclass(frozen=True)
class WorkshopRow:
    row: Row
    actor_count: int
    valid_count: bool


@dataclass(frozen=True)
class PetWorkshopIndex:
    rows: MappingProxyType
    row_count: int
    upper_bound: int
    ambiguous_ids: tuple[int, ...]
    missing_members: tuple[str, ...]
    sources: tuple[dict, ...]
    valid_schema: bool

    @classmethod
    def from_table(cls, table, missing_members=()):
        upper_bound = max(table.by_key, default=0) if table.registration.key_column == 1 else 0
        ambiguous = table.ambiguous if upper_bound > 65529 else ()
        rows = {}
        if table.registration.key_column == 1:
            for key, row in sorted(table.by_key.items()):
                if key in ambiguous:
                    continue
                raw = row.cells[ACTOR_COUNT_COLUMN] if len(row.cells) > ACTOR_COUNT_COLUMN else ""
                try:
                    if table.type_code(ACTOR_COUNT_COLUMN) != 0:
                        raise ValueError("actor count requires an integer column")
                    value = parse_int(raw or "0")
                except ValueError:
                    rows[key] = WorkshopRow(row, 0, False)
                    continue
                count = value if 0 < value < (2**31 - 1) else 0
                rows[key] = WorkshopRow(row, count, True)
        return cls(MappingProxyType(rows), len(table.records), max(upper_bound, 0), tuple(sorted(ambiguous)),
                   tuple(missing_members), table.members,
                   table.registration.key_column == 1 and table.type_code(ACTOR_COUNT_COLUMN) == 0)

    def actor_ordinals(self, workshop_id):
        entry = self.rows.get(workshop_id)
        if entry is None or not 0 <= workshop_id < self.upper_bound:
            return range(0)
        return range(1, entry.actor_count + 1)

    def query(self, workshop_id):
        entry = self.rows.get(workshop_id)
        if entry is None:
            status = "ambiguous_row" if workshop_id in self.ambiguous_ids else "missing_row"
            return {"workshop_id": workshop_id, "status": status}
        scanned = 0 <= workshop_id < self.upper_bound
        raw = entry.row.cells[ACTOR_COUNT_COLUMN] if len(entry.row.cells) > ACTOR_COUNT_COLUMN else None
        return {"workshop_id": workshop_id, "status": "scanned" if scanned else "outside_scan",
                "source": {"path": entry.row.path, "line": entry.row.line}, "actor_count_raw": raw,
                "actor_count_valid": entry.valid_count, "actor_count": len(self.actor_ordinals(workshop_id))}

    def summary(self):
        invalid = sum(not row.valid_count for row in self.rows.values())
        status = "loaded"
        if not self.valid_schema:
            status = "incompatible_schema"
        elif self.missing_members or self.ambiguous_ids or invalid:
            status = "partial"
        return {"status": status,
                "table_id": PET_WORKSHOP_TABLE, "rows": self.row_count, "scan_upper_bound": self.upper_bound,
                "scanned_rows": sum(0 <= key < self.upper_bound for key in self.rows),
                "actor_entries": sum(len(self.actor_ordinals(key)) for key in self.rows),
                "invalid_actor_counts": invalid, "ambiguous_ids": self.ambiguous_ids,
                "missing_members": self.missing_members, "sources": self.sources}
