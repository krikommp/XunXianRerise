"""Index static skill groups and their ordered references to method rows."""

from collections import Counter
from dataclasses import dataclass
from types import MappingProxyType

from read_table import parse_int
from table_loader import Row

GROUP_TABLES = (181, 184, 187, 190, 193, 196, 214, 217, 220, 1362, 1365)
METHOD_TABLES = tuple(group_id + 1 for group_id in GROUP_TABLES)
TRIGGER_TABLES = tuple(method_id + 1 for method_id in METHOD_TABLES)
METHOD_GROUP_INPUTS = (*METHOD_TABLES, *TRIGGER_TABLES, *GROUP_TABLES)
UNIT_TABLES = (199, 226, 228, 230, 1402, 1412)
UNIT_TRIGGER_TABLES = tuple(table_id + 1 for table_id in UNIT_TABLES)
METHOD_UNIT_INPUTS = (*UNIT_TABLES, *UNIT_TRIGGER_TABLES)


def method_unit(manager, unit_id):
    """Resolve the unit and its own trigger bank in registration order."""
    for bank in UNIT_TABLES:
        try:
            table = manager.table(bank)
        except KeyError:
            continue
        if unit_id in table.by_key:
            return table.row(unit_id).cells, bank + 1
    raise ValueError(f"unknown method unit: {unit_id}")


@dataclass(frozen=True)
class MethodRecord:
    table_id: int
    row: Row

    def source(self):
        return {"table_id": self.table_id, "path": self.row.path, "line": self.row.line}


@dataclass(frozen=True)
class MethodGroup:
    record: MethodRecord
    method_ids: tuple[int, ...]


@dataclass(frozen=True)
class TriggerEntry:
    trigger_id: int
    record: MethodRecord | None
    status: str
    event_type: int | None = None
    startup_admitted: bool | None = None
    raw_type: int | None = None

    def detail(self):
        return {"trigger_id": self.trigger_id, "status": self.status,
                "source": self.record.source() if self.record is not None else None,
                "event_type": self.event_type, "startup_admitted": self.startup_admitted, "raw_type": self.raw_type}


def _trigger_entry(trigger_id, table_id, row):
    record = MethodRecord(table_id, row)
    try:
        event = parse_int(row.cells[1] or "0") & 255 if len(row.cells) > 1 else 0
        raw_type = parse_int(row.cells[2] or "0") if len(row.cells) > 2 else 0
    except ValueError:
        return TriggerEntry(trigger_id, record, "invalid_trigger_fields")
    category = raw_type // 10000 - 1 if 10000 <= raw_type <= 39999 else raw_type
    return TriggerEntry(trigger_id, record, "found", event, category in (0, 1) and event <= 7, raw_type)


def _index(tables, sequence, *, groups=False):
    records, loaded, invalid_schema = {}, [], []
    duplicate_rows = invalid_rows = 0
    for table_id in sequence:
        table = tables.get(table_id)
        if table is None:
            continue
        if table.registration.key_column != 1 or (groups and table.type_code(2) != 4):
            invalid_schema.append(table_id)
            continue
        loaded.append(table_id)
        for row in table.records:
            try:
                key = parse_int(row.cells[1])
                raw = row.cells[2] if groups and len(row.cells) > 2 else ""
                ids = tuple(parse_int(token) for token in raw.split("*")) if raw else ()
            except (IndexError, ValueError):
                invalid_rows += 1
                continue
            if key in records:
                duplicate_rows += 1
                continue
            record = MethodRecord(table_id, row)
            records[key] = MethodGroup(record, ids) if groups else record
    return MappingProxyType(records), {
        "loaded_tables": loaded, "unavailable_tables": [table_id for table_id in sequence if table_id not in tables],
        "incompatible_tables": invalid_schema, "duplicate_rows": duplicate_rows, "invalid_rows": invalid_rows,
    }


def _triggers(tables, methods, sequence):
    available = {key: tables[key] for key in sequence
                 if key in tables and tables[key].registration.key_column == 0}
    # For verified array-index ranges, a repeated key uses the last row slot.
    direct = {key for key, table in available.items()
              if table.by_key and 0 <= min(table.by_key) <= max(table.by_key) <= 65529}
    references = {}
    invalid_rows = 0
    for key, method in methods.items():
        raw = method.row.cells[2] if len(method.row.cells) > 2 else ""
        if not raw:
            continue
        try:
            ids = tuple(parse_int(token) for token in raw.split("*"))
        except ValueError:
            invalid_rows += 1
            continue
        table_id = method.table_id + 1
        table = available.get(table_id)
        edges = []
        for trigger_id in ids:
            if table is None:
                edges.append(TriggerEntry(trigger_id, None, "table_unavailable"))
            elif trigger_id in table.ambiguous and table_id not in direct:
                edges.append(TriggerEntry(trigger_id, None, "ambiguous_trigger"))
            elif (row := table.by_key.get(trigger_id)) is not None:
                edges.append(_trigger_entry(trigger_id, table_id, row))
            else:
                edges.append(TriggerEntry(trigger_id, None, "missing_trigger"))
        references[key] = tuple(edges)
    return MappingProxyType(references), {
        "loaded_tables": list(available),
        "unavailable_tables": [table_id for table_id in sequence if table_id not in available],
        "invalid_method_rows": invalid_rows,
    }


@dataclass(frozen=True)
class MethodGroupIndex:
    methods: MappingProxyType
    groups: MappingProxyType
    method_sources: dict
    group_sources: dict
    missing_members: dict
    triggers: MappingProxyType
    trigger_sources: dict
    children: MappingProxyType

    @classmethod
    def from_tables(cls, tables, missing_members, *, unit_index=None):
        methods, method_sources = _index(tables, METHOD_TABLES)
        groups, group_sources = _index(tables, GROUP_TABLES, groups=True)
        triggers, trigger_sources = _triggers(tables, methods, TRIGGER_TABLES)
        missing = {table_id: missing_members[table_id] for table_id in METHOD_GROUP_INPUTS if table_id in missing_members}
        children = _children(triggers, unit_index.units if unit_index is not None else {},
                             complete=unit_index is not None and unit_index.complete)
        return cls(methods, groups, method_sources, group_sources, missing, triggers, trigger_sources, children)

    def resolve(self, group_id, ordinal):
        group = self.groups.get(group_id)
        if group is None or not 0 <= ordinal < len(group.method_ids):
            return None
        return self.methods.get(group.method_ids[ordinal])

    def query(self, group_id, ordinal):
        group = self.groups.get(group_id)
        result = {"group_id": group_id, "ordinal": ordinal}
        if group is None:
            return {**result, "status": "missing_group"}
        result.update(group=group.record.source(), method_count=len(group.method_ids))
        if not 0 <= ordinal < len(group.method_ids):
            return {**result, "status": "ordinal_out_of_range"}
        return {**result, **self.query_method(group.method_ids[ordinal])}

    def query_method(self, method_id):
        method = self.methods.get(method_id)
        if method is None:
            return {"method_id": method_id, "status": "missing_method"}
        return {"method_id": method_id, "status": "found", "method": method.source(),
                "triggers": _trigger_details(self.triggers.get(method_id, ()), self.children, method_id)}

    def startup_events(self, method_id):
        """Return admitted static trigger records grouped by event type in reference order."""
        by_event = {}
        for entry in self.triggers.get(method_id, ()):
            if entry.startup_admitted:
                by_event.setdefault(entry.event_type, []).append(entry)
        return {event_type: tuple(entries) for event_type, entries in by_event.items()}

    def summary(self):
        refs = sum(len(group.method_ids) for group in self.groups.values())
        unresolved = sum(method_id not in self.methods for group in self.groups.values() for method_id in group.method_ids)
        diagnostics = ("unavailable_tables", "incompatible_tables", "invalid_rows")
        partial = (self.missing_members or any(self.trigger_sources[key] for key in ("unavailable_tables", "invalid_method_rows"))
                   or any(source[key] for source in (self.method_sources, self.group_sources) for key in diagnostics))
        trigger_count = sum(map(len, self.triggers.values()))
        unresolved_triggers = sum(entry.record is None for entries in self.triggers.values() for entry in entries)
        admitted_triggers = sum(entry.startup_admitted is True for entries in self.triggers.values() for entry in entries)
        return {"status": "partial" if partial else "loaded", "groups": len(self.groups), "methods": len(self.methods),
                "empty_groups": sum(not group.method_ids for group in self.groups.values()),
                "references": refs, "unresolved_references": unresolved, "missing_members": self.missing_members,
                "group_sources": self.group_sources, "method_sources": self.method_sources,
                "trigger_sources": self.trigger_sources, "trigger_references": trigger_count,
                "unresolved_trigger_references": unresolved_triggers, "startup_admitted_triggers": admitted_triggers,
                "child_references": len(self.children),
                "child_reference_status": _child_status_counts(self.children)}


@dataclass(frozen=True)
class ChildUnitReference:
    unit_id: int | None
    target: MethodRecord | None
    status: str

    def detail(self):
        result = {"unit_id": self.unit_id, "status": self.status,
                  "source": self.target.source() if self.target is not None else None}
        if self.status == "runtime_value":
            result["runtime_key"] = -10000 - self.unit_id
        return result


def _child_reference(entry, units, complete):
    fields = entry.record.row.cells
    try:
        unit_id = parse_int((fields[4] or "0") if len(fields) > 4 else "0")
    except ValueError:
        return ChildUnitReference(None, None, "invalid_unit_id")
    if unit_id < -10000:
        return ChildUnitReference(unit_id, None, "runtime_value")
    target = units.get(unit_id)
    status = "found" if target is not None else ("missing_unit" if complete else "unit_tables_incomplete")
    return ChildUnitReference(unit_id, target, status)


def _children(triggers, units, *, complete):
    return MappingProxyType({(owner_id, ordinal): _child_reference(entry, units, complete)
                             for owner_id, entries in triggers.items() for ordinal, entry in enumerate(entries)
                             if entry.startup_admitted and entry.raw_type == 10002})


def _trigger_details(entries, children, owner_id):
    result = []
    for ordinal, entry in enumerate(entries):
        item = entry.detail()
        child = children.get((owner_id, ordinal))
        if child is not None:
            item["child_unit"] = child.detail()
        result.append(item)
    return result


def _child_status_counts(children):
    return dict(Counter(entry.status for entry in children.values()))


def _unit_tables_complete(sources, missing_members):
    return not (sources["unavailable_tables"] or sources["incompatible_tables"] or sources["invalid_rows"]
                or any(key in missing_members for key in UNIT_TABLES))


@dataclass(frozen=True)
class MethodUnitIndex:
    units: MappingProxyType
    triggers: MappingProxyType
    children: MappingProxyType
    unit_sources: dict
    trigger_sources: dict
    missing_members: dict

    @property
    def complete(self):
        return _unit_tables_complete(self.unit_sources, self.missing_members)

    @classmethod
    def from_tables(cls, tables, missing_members):
        units, unit_sources = _index(tables, UNIT_TABLES)
        triggers, trigger_sources = _triggers(tables, units, UNIT_TRIGGER_TABLES)
        missing = {key: missing_members[key] for key in METHOD_UNIT_INPUTS if key in missing_members}
        children = _children(triggers, units, complete=_unit_tables_complete(unit_sources, missing))
        return cls(units, triggers, children, unit_sources, trigger_sources, missing)

    def query(self, unit_id):
        unit = self.units.get(unit_id)
        if unit is None:
            return {"unit_id": unit_id, "status": "missing_unit"}
        return {"unit_id": unit_id, "status": "found", "source": unit.source(),
                "triggers": _trigger_details(self.triggers.get(unit_id, ()), self.children, unit_id)}

    def summary(self):
        partial = (self.missing_members or self.unit_sources["unavailable_tables"] or
                   self.unit_sources["incompatible_tables"] or self.unit_sources["invalid_rows"] or
                   self.trigger_sources["unavailable_tables"] or self.trigger_sources["invalid_method_rows"])
        return {
            "status": "partial" if partial else "loaded", "units": len(self.units), "missing_members": self.missing_members,
            "unit_sources": self.unit_sources, "trigger_sources": self.trigger_sources,
            "trigger_references": sum(map(len, self.triggers.values())),
            "unresolved_trigger_references": sum(entry.record is None for entries in self.triggers.values() for entry in entries),
            "startup_admitted_triggers": sum(entry.startup_admitted is True for entries in self.triggers.values() for entry in entries),
            "child_references": len(self.children),
            "resolved_child_references": sum(entry.target is not None for entry in self.children.values()),
        }
