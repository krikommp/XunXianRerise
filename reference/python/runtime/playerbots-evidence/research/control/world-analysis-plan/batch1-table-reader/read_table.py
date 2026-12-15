"""Read one registered server table from local files using Python and dpk_lib."""

import argparse
import csv
import hashlib
import io
import json
import math
import re
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from dpk_lib import BLOCK, Dpk

INDEX = "index_list.txt"
INTEGER = re.compile(r"[+-]?[0-9]+")
REAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


class MissingResource(FileNotFoundError):
    def __init__(self, path, disk, pack):
        super().__init__(path)
        self.disk = str(disk)
        self.pack = str(pack)


def resource_path(path):
    path = path.replace("\\", "/")
    if any(part in ("", ".", "..") or ":" in part or "\0" in part for part in path.split("/")):
        raise ValueError(f"invalid mount-relative path: {path!r}")
    return path


def directory(pack):
    """Walk the two catalog streams, following the layout in mb_diff_lib.py."""
    if len(pack.bytes) != pack.block_count * BLOCK or pack.block_count <= 2:
        raise ValueError("invalid DPK block count or file length")
    index = pack.extract(1)
    names = pack.extract(2)
    entries = {}
    parents = []
    pos = 0
    while pos < len(index):
        tag = index[pos]
        pos += 1
        if tag == 3:
            if parents:
                parents.pop()
            elif pos != len(index):
                raise ValueError("unexpected DPK root directory end")
            continue
        if tag not in (1, 2):
            raise ValueError(f"unexpected DPK directory tag {tag} at byte {pos - 1}")
        (offset,) = struct.unpack_from("<I", index, pos)
        pos += 4
        end = names.find(b"\0", offset)
        if offset >= len(names) or (offset and names[offset - 1] != 0) or end < 0:
            raise ValueError(f"invalid DPK name offset {offset}")
        name = resource_path(names[offset:end].decode("gb18030"))
        if "/" in name:
            raise ValueError(f"invalid DPK directory component {name!r}")
        if tag == 2:
            parents.append(name)
            continue
        (block,) = struct.unpack_from("<I", index, pos)
        pos += 4
        path = "/".join([*parents, name])
        if not 2 < block < pack.block_count or path in entries:
            raise ValueError(f"duplicate path or invalid DPK root block: {path}")
        entries[path] = block
    if parents:
        raise ValueError("unclosed DPK directory")
    return entries


@dataclass(frozen=True)
class Resource:
    path: str
    source: str
    location: Path
    data: bytes
    root_block: int | None = None

    def provenance(self):
        return {"path": self.path, "source": self.source, "location": str(self.location),
                "root_block": self.root_block, "size_bytes": len(self.data),
                "sha256": hashlib.sha256(self.data).hexdigest()}


class Resources:
    def __init__(self, loose_root, pack_path):
        self.loose_root = Path(loose_root).resolve()
        self.pack_path = Path(pack_path).resolve()
        self.pack = None
        self.entries = None

    def read(self, relative):
        relative = resource_path(relative)
        disk = self.loose_root.joinpath(*PurePosixPath(relative).parts).resolve()
        if not disk.is_relative_to(self.loose_root):
            raise ValueError(f"loose file is outside the mount: {relative}")
        try:
            return Resource(relative, "disk", disk, disk.read_bytes())
        except (FileNotFoundError, NotADirectoryError):
            pass
        if self.pack is None:
            pack = Dpk(self.pack_path)
            self.entries = directory(pack)
            self.pack = pack
        block = self.entries.get(relative)
        if block is None:
            raise MissingResource(relative, disk, self.pack_path)
        return Resource(relative, "pack", self.pack_path, self.pack.extract(block), block)


def table_encoding(data, encoding):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    return encoding


def rows(data, encoding):
    source = io.StringIO(data.decode(table_encoding(data, encoding)), newline="")
    parser = csv.reader(source, delimiter="\t", strict=True)
    for record, fields in enumerate(parser):
        yield record, parser.line_num, fields


def parse_int(raw):
    token = raw.strip()
    if INTEGER.fullmatch(token) is None:
        raise ValueError(f"expected decimal integer, got {raw!r}")
    value = int(token)
    if not -(2**31) <= value < 2**31:
        raise ValueError(f"integer outside signed 32-bit range: {raw!r}")
    return value


def parse_float(raw):
    token = raw.strip()
    if REAL.fullmatch(token) is None:
        raise ValueError(f"expected decimal float, got {raw!r}")
    value = struct.unpack("<f", struct.pack("<f", float(token)))[0]
    if not math.isfinite(value):
        raise ValueError(f"float outside finite binary32 range: {raw!r}")
    return value


@dataclass(frozen=True)
class Registration:
    table_id: int
    path: str
    key_column: int
    first_record: int
    side: int
    types: tuple[int, ...]
    index_line: int
    index_cells: tuple[str, ...]


def find_registration(data, table_id, encoding):
    matches = [(line, fields) for record, line, fields in rows(data, encoding)
               if record >= 1 and len(fields) > 1 and INTEGER.fullmatch(fields[1].strip())
               and parse_int(fields[1]) == table_id]
    if not matches:
        raise LookupError(f"unregistered table ID {table_id}")
    if len(matches) != 1:
        raise ValueError(f"duplicate registration for table ID {table_id}")
    line, fields = matches[0]
    if len(fields) < 7 or not fields[2] or "*" in fields[2]:
        raise ValueError(f"table {table_id} requires exactly one indexed filename")
    key, first, side = map(parse_int, fields[3:6])
    if key < 0 or first < 0 or side not in (0, 1):
        raise ValueError(f"table {table_id} is outside the supported keyed server tables")
    if len(fields) > 7 and fields[7].strip():
        raise ValueError(f"table {table_id} requires a server column projection")
    types = tuple(map(parse_int, fields[6].split("*"))) if fields[6].strip() else ()
    if any(code not in range(8) for code in types):
        raise ValueError(f"table {table_id} has an unsupported column type")
    return Registration(table_id, resource_path(fields[2] + ".txt"), key, first, side,
                        types, line, tuple(fields))


def typed_value(raw, code):
    if raw is None or raw == "":
        return raw
    if code == 0:
        return parse_int(raw)
    if code == 2:
        return parse_float(raw)
    if code >= 4:
        return [typed_value(item, code - 4) for item in raw.split("*")]
    return raw


def read_table(resources, table_id, row_ids, columns, encoding="gb18030"):
    index = resources.read(INDEX)
    reg = find_registration(index.data, table_id, encoding)
    member = resources.read(reg.path)
    requested_rows = set(row_ids)
    found = {}
    for record, line, fields in rows(member.data, encoding):
        if record < reg.first_record or len(fields) <= reg.key_column:
            continue
        raw_key = fields[reg.key_column].strip()
        if INTEGER.fullmatch(raw_key) is None or (key := parse_int(raw_key)) not in requested_rows:
            continue
        if key in found:
            raise ValueError(f"duplicate logical row key {key} in {reg.path}")
        values = []
        for col in columns:
            raw = fields[col] if col < len(fields) else None
            code = reg.types[min(col, len(reg.types) - 1)] if reg.types else 3
            values.append({"column": col, "type_code": code, "raw": raw,
                           "value": typed_value(raw, code)})
        found[key] = {"key": key, "source_line": line, "fields": values}
    missing = requested_rows - found.keys()
    if missing:
        raise LookupError(f"{reg.path} lacks logical row key(s) {sorted(missing)}")
    return {"table_id": table_id, "index": index.provenance(),
            "registration": {"index_line": reg.index_line, "key_column": reg.key_column,
                             "first_record": reg.first_record, "side": reg.side,
                             "column_types": reg.types, "index_cells": reg.index_cells},
            "table": member.provenance(), "rows": [found[key] for key in row_ids]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", required=True, type=Path)
    parser.add_argument("--loose-root", required=True, type=Path)
    parser.add_argument("--table", required=True, type=int)
    parser.add_argument("--row", action="append", required=True, type=int)
    parser.add_argument("--column", action="append", required=True, type=int)
    parser.add_argument("--encoding", default="gb18030")
    args = parser.parse_args()
    if args.table <= 0 or min(args.column) < 0:
        parser.error("table must be positive and columns must be zero-based nonnegative integers")
    try:
        result = read_table(Resources(args.loose_root, args.pack), args.table,
                            args.row, args.column, args.encoding)
    except MissingResource as exc:
        print(json.dumps({"error": "resource_missing", "path": exc.args[0],
                          "disk": exc.disk, "pack": exc.pack}), file=sys.stderr)
        return 2
    except (OSError, LookupError, ValueError, csv.Error, struct.error, OverflowError, zlib.error) as exc:
        print(json.dumps({"error": "read_failed", "detail": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
