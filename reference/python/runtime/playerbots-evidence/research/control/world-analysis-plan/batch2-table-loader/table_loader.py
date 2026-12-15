"""Offline tables loaded at startup and queried without any resource I/O."""

import csv
import hashlib
import struct
import zlib
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from read_table import INDEX, INTEGER, MissingResource, Resource, Resources, parse_int
from read_table import resource_path, rows, typed_value

MEMBER_ERRORS = (OSError, ValueError, csv.Error, struct.error, zlib.error)


class TableLoadError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


class MissingTable(KeyError):
    pass


class MissingRow(KeyError):
    pass


class AmbiguousRow(KeyError):
    pass


class TableReferenceError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


class Mount:
    """One index namespace. A loose-only namespace has no package fallback."""

    def __init__(self, loose_root, pack=None):
        self.root = Path(loose_root).resolve()
        self.resources = Resources(self.root, pack) if pack is not None else None

    def read(self, path):
        if self.resources is not None:
            return self.resources.read(path)
        target = self.root.joinpath(*PurePosixPath(resource_path(path)).parts).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError(f"loose resource outside mount: {path}")
        try:
            return Resource(path, "disk", target, target.read_bytes())
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise MissingResource(path, target, None) from exc


def read_rows(raw):
    """Yield records with one-based physical end-lines, including quoted multiline cells."""
    return rows(raw, "gb18030")


def describe(resource, path):
    if isinstance(resource, Resource):
        return resource.provenance()
    return {"path": path, "source": resource.source, "location": str(resource.origin),
            "root_block": getattr(resource, "root_block", None), "size_bytes": len(resource.data),
            "sha256": hashlib.sha256(resource.data).hexdigest()}


@dataclass(frozen=True)
class Registration:
    table_id: int
    line: int
    cells: tuple[str, ...]
    source_ordinal: int | None = None
    line_start: int | None = None

    @property
    def side(self):
        return parse_int(self.cells[5])

    @property
    def declared_paths(self):
        return tuple(stem + ".txt" for stem in self.cells[2].split("*"))

    @property
    def paths(self):
        # Both catalog paths begin with '/' inside a filename prefixed by the mount.
        return tuple(resource_path(name.removeprefix("/")) for name in self.declared_paths)

    @property
    def key_column(self):
        return parse_int(self.cells[3])

    @property
    def first_record(self):
        return parse_int(self.cells[4])

    @property
    def type_tokens(self):
        declaration = self.cells[6].strip()
        return tuple(token.strip() for token in declaration.split("*")) if declaration else ()

    @property
    def types(self):
        codes = []
        for token in self.type_tokens:
            # The original index is an integer array built with atol; 386 contains "4s".
            prefix = INTEGER.match(token)
            if prefix is None:
                raise ValueError(f"column type has no decimal prefix: {token!r}")
            codes.append(parse_int(prefix[0]))
        return tuple(codes)


@dataclass(frozen=True)
class Catalog:
    index: dict
    registrations: MappingProxyType

    @classmethod
    def read(cls, read):
        index = read(INDEX)
        registrations = {}
        line_start = 1
        for record, line, fields in read_rows(index.data):
            start = line_start
            line_start = line + 1
            if record == 0 or not any(fields):
                continue
            if len(fields) < 7:
                raise TableLoadError("invalid_index", f"registration on index line {line} is too short")
            table_id = parse_int(fields[1])
            if table_id <= 0 or table_id in registrations:
                raise TableLoadError("invalid_index", f"invalid or duplicate table ID {table_id}")
            registrations[table_id] = Registration(table_id, line, tuple(fields), record, start)
        return cls(describe(index, INDEX), MappingProxyType(registrations))


@dataclass(frozen=True)
class Row:
    path: str
    line: int
    cells: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    registration: Registration
    members: tuple[dict, ...]
    by_key: MappingProxyType
    records: tuple[Row, ...]
    ambiguous: frozenset[int]
    invalid_keys: int
    column_types: tuple[int, ...]

    def row(self, key):
        if self.registration.key_column == -1:
            raise MissingRow(f"table {self.registration.table_id} uses ordinal lookup; use row_at()")
        if key in self.ambiguous:
            raise AmbiguousRow((self.registration.table_id, key))
        try:
            return self.by_key[key]
        except KeyError as exc:
            raise MissingRow((self.registration.table_id, key)) from exc

    def row_at(self, ordinal):
        if 0 <= ordinal < len(self.records):
            return self.records[ordinal]
        raise MissingRow((self.registration.table_id, ordinal))

    def type_code(self, column):
        return self.column_types[min(column, len(self.column_types) - 1)] if self.column_types else 3

    def cell(self, key, column):
        if column < 0:
            raise IndexError(f"negative table column: {column}")
        row = self.row(key)
        raw = row.cells[column] if column < len(row.cells) else None
        return raw, self.type_code(column)


def row_key(row, key_column):
    token = row.cells[key_column].strip() if key_column < len(row.cells) else ""
    if INTEGER.fullmatch(token) is not None:
        try:
            return parse_int(token)
        except ValueError:
            pass
    return None


def load_table(reg, read, *, missing_members=None, source_records=None):
    """Collect and skip missing member paths when given a list; otherwise require every member."""
    if reg.side not in (0, 1):
        raise TableLoadError("filtered_side", f"table {reg.table_id} side={reg.side}")
    try:
        key_column, first_record, types = reg.key_column, reg.first_record, reg.types
        paths = reg.paths
    except ValueError as exc:
        raise TableLoadError("unsupported_registration", str(exc)) from exc
    if key_column < -1 or first_record < 0 or any(code not in range(8) for code in types):
        raise TableLoadError("unsupported_registration", f"table {reg.table_id}: {reg.cells[3:7]}")
    if len(reg.cells) > 7 and reg.cells[7].strip():
        raise TableLoadError("unsupported_server_projection", f"table {reg.table_id}: {reg.cells[7]}")
    members, records, by_key, ambiguous = [], [], {}, set()
    invalid = 0
    for member_order, path in enumerate(paths):
        try:
            member = read(path)
        except FileNotFoundError as exc:
            if missing_members is None:
                raise TableLoadError("missing_member", path) from exc
            missing_members.append(path)
            continue
        except MEMBER_ERRORS as exc:
            raise TableLoadError("invalid_member", f"{path}: {exc}") from exc
        members.append(describe(member, path))
        try:
            line_start = 1
            for record, line, fields in read_rows(member.data):
                kind = "prefix" if record < first_record else ("row" if any(fields) else "blank")
                if source_records is not None:
                    source_records.append((kind, member_order, path, record, line_start, line, tuple(fields)))
                line_start = line + 1
                if kind != "row":
                    continue
                row = Row(path, line, tuple(fields))
                records.append(row)
                if key_column == -1:
                    continue
                key = row_key(row, key_column)
                if key is None:
                    invalid += 1
                    continue
                if key in by_key:
                    ambiguous.add(key)
                by_key[key] = row
        except UnicodeError as exc:
            raise TableLoadError("text_decode", f"{path}: {exc}") from exc
        except csv.Error as exc:
            raise TableLoadError("invalid_tsv", f"{path}: {exc}") from exc
    return Table(reg, tuple(members), MappingProxyType(by_key), tuple(records),
                 frozenset(ambiguous), invalid, types)


@dataclass(frozen=True)
class TableManager:
    index: MappingProxyType
    tables: MappingProxyType

    @classmethod
    def load(cls, read, table_ids):
        """Snapshot tables from a read(path) callback returning data, source and origin."""
        read_once = lru_cache(maxsize=None)(read)
        catalog = Catalog.read(read_once)
        selected = {}
        for table_id in dict.fromkeys(table_ids):
            if table_id not in catalog.registrations:
                raise MissingTable(table_id)
            selected[table_id] = load_table(catalog.registrations[table_id], read_once)
        return cls(MappingProxyType(catalog.index), MappingProxyType(selected))

    def table(self, table_id):
        try:
            return self.tables[table_id]
        except KeyError as exc:
            raise MissingTable(table_id) from exc

    def raw(self, table_id, key, column):
        return self.table(table_id).cell(key, column)[0]

    def value(self, table_id, key, column):
        raw, code = self.table(table_id).cell(key, column)
        return typed_value(raw, code)

    def follow_array(self, source_table, key, column, ordinal, target_table):
        """Resolve an integer-array slot (zero-based) and return its key and target row."""
        raw, code = self.table(source_table).cell(key, column)
        if code != 4 or not raw:
            raise TableReferenceError("invalid_reference", f"table {source_table} row {key} column {column}")
        # The source row can contain non-reference fields; validate only the selected array entry.
        entries = raw.split("*")
        if not 0 <= ordinal < len(entries):
            raise TableReferenceError("ordinal_out_of_range", f"array index {ordinal}, size {len(entries)}")
        try:
            reference = parse_int(entries[ordinal])
        except ValueError as exc:
            raise TableReferenceError("invalid_reference", str(exc)) from exc
        if reference <= 0:
            raise TableReferenceError("invalid_reference", f"row reference must be positive: {reference}")
        return reference, self.table(target_table).row(reference)


def inspect_cells(table):
    """Audit numeric conversion separately from whether rows load and can be addressed."""
    counts = Counter()
    example = None
    for row in table.records:
        for column, raw in enumerate(row.cells):
            code = table.type_code(column)
            if not raw or code not in (0, 2, 4, 6):
                continue
            try:
                typed_value(raw, code)
            except (ValueError, struct.error, OverflowError):
                counts[code] += 1
                if example is None:
                    example = {"path": row.path, "line": row.line, "column": column,
                               "type_code": code, "raw_prefix": raw[:70]}
    return counts, example
