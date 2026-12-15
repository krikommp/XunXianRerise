"""Build the static category-to-row index from the loaded main item table."""

from collections import defaultdict
from dataclasses import dataclass
from types import MappingProxyType

from read_table import parse_int
from table_loader import Row

ITEM_TABLE = 41
CATEGORY_COLUMN = 3


@dataclass(frozen=True)
class ItemCandidate:
    item_id: int | None
    row: Row


@dataclass(frozen=True)
class ItemCategoryIndex:
    groups: MappingProxyType
    rows: int
    skipped_empty: int
    skipped_invalid: int
    missing_members: tuple[str, ...]
    valid_schema: bool

    @classmethod
    def from_table(cls, table, missing_members=()):
        groups = defaultdict(list)
        empty = invalid = 0
        valid_schema = table.registration.key_column == 0 and table.type_code(CATEGORY_COLUMN) == 0
        if valid_schema:
            for row in table.records:
                raw = row.cells[CATEGORY_COLUMN] if len(row.cells) > CATEGORY_COLUMN else ""
                if not raw:
                    empty += 1
                    continue
                try:
                    category = parse_int(raw)
                except ValueError:
                    invalid += 1
                    continue
                try:
                    item_id = parse_int(row.cells[0])
                except ValueError:
                    item_id = None
                groups[category].append(ItemCandidate(item_id, row))
        # Native inserts each same-key row before the current lower bound.
        ordered = {category: tuple(reversed(rows)) for category, rows in sorted(groups.items())}
        return cls(MappingProxyType(ordered), len(table.records), empty, invalid, tuple(missing_members), valid_schema)

    def candidates(self, category):
        return self.groups.get(category, ())

    def summary(self):
        status = "loaded"
        if not self.valid_schema:
            status = "incompatible_schema"
        elif self.missing_members or self.skipped_invalid:
            status = "partial"
        return {"status": status, "table_id": ITEM_TABLE, "category_column": CATEGORY_COLUMN,
                "rows": self.rows, "categories": len(self.groups),
                "indexed_rows": sum(map(len, self.groups.values())),
                "skipped_empty": self.skipped_empty, "skipped_invalid": self.skipped_invalid,
                "missing_members": self.missing_members}
