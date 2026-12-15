"""Build the cold-start skill-to-passive-group index from its two resident tables."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from types import MappingProxyType

from read_table import parse_int
from table_loader import Row

PASSIVE_GROUP_INPUTS = (1041, 1039)
GROUP_TABLE, SKILL_TABLE = PASSIVE_GROUP_INPUTS
RANGE_COLUMN = 7
SKILL_ID_COLUMN = 17


def _cell(row, column):
    return row.cells[column] if column < len(row.cells) else ""


def _source(table_id, row):
    return {"table_id": table_id, "path": row.path, "line": row.line}


@dataclass(frozen=True)
class PassiveAssignment:
    group_id: int
    record_key: int
    group: Row
    skill: Row


@dataclass(frozen=True)
class PassiveGroupIndex:
    assignments: MappingProxyType
    counts: MappingProxyType
    status: str
    missing_members: tuple
    sources: tuple

    @classmethod
    def from_tables(cls, tables, missing_members):
        groups, skills = (tables.get(key) for key in PASSIVE_GROUP_INPUTS)
        missing = tuple(path for key in PASSIVE_GROUP_INPUTS for path in missing_members.get(key, ()))
        sources = tuple(member for table in (groups, skills) if table is not None for member in table.members)
        counts = dict(group_rows=0, empty_endpoints=0, reversed_ranges=0, invalid_endpoints=0,
                      references=0, missing_references=0, zero_skill_ids=0, invalid_skill_ids=0,
                      writes=0, overwrites=0)
        assignments = {}
        if groups is None or skills is None:
            status = "tables_unavailable"
        elif (groups.registration.key_column != 1 or skills.registration.key_column != 1
              or groups.type_code(RANGE_COLUMN) != 4 or skills.type_code(SKILL_ID_COLUMN) != 0):
            status = "incompatible_schema"
        else:
            skill_rows = dict(skills.by_key)
            # This lookup uses the record's integer key, including the archived blank key read as zero.
            for row in skills.records:
                try:
                    key = parse_int(_cell(row, 1).strip() or "0")
                except ValueError:
                    continue
                if key == 0:
                    skill_rows[0] = row
            skill_keys = sorted(skill_rows)
            for row in groups.records:
                counts["group_rows"] += 1
                values = _cell(row, RANGE_COLUMN).split("*", 2)[:2]
                endpoints = (values + [""])[:2]
                counts["empty_endpoints"] += not any(value.strip() for value in endpoints)
                try:
                    group_id = parse_int(_cell(row, 1).strip() or "0")
                    first, last = (parse_int(value.strip() or "0") for value in endpoints)
                except ValueError:
                    counts["invalid_endpoints"] += 1
                    continue
                if first > last:
                    counts["reversed_ranges"] += 1
                    continue
                lo, hi = bisect_left(skill_keys, first), bisect_right(skill_keys, last)
                counts["references"] += last - first + 1
                counts["missing_references"] += last - first + 1 - (hi - lo)
                for record_key in skill_keys[lo:hi]:
                    skill = skill_rows[record_key]
                    try:
                        skill_id = parse_int(_cell(skill, SKILL_ID_COLUMN).strip() or "0")
                    except ValueError:
                        counts["invalid_skill_ids"] += 1
                        continue
                    if skill_id == 0:
                        counts["zero_skill_ids"] += 1
                        continue
                    counts["writes"] += 1
                    counts["overwrites"] += skill_id in assignments
                    assignments[skill_id] = PassiveAssignment(group_id, record_key, row, skill)
            status = ("partial" if missing or not groups.members or not skills.members
                      or counts["invalid_endpoints"] or counts["invalid_skill_ids"] else "loaded")
        return cls(MappingProxyType(assignments), MappingProxyType(counts), status, missing, sources)

    def query(self, skill_id):
        result = {"skill_id": skill_id}
        match = self.assignments.get(skill_id)
        if match is None:
            return {**result, "status": "skill_missing" if self.status == "loaded" else self.status}
        return {**result, "status": "found", "group_id": match.group_id, "record_key": match.record_key,
                "group": _source(GROUP_TABLE, match.group), "record": _source(SKILL_TABLE, match.skill)}

    def summary(self):
        return {"status": self.status, "skills": len(self.assignments), **self.counts,
                "missing_members": self.missing_members, "sources": self.sources}
