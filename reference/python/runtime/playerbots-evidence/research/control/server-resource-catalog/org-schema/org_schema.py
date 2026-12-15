"""Read organization field metadata from the recovery archive or an unpacked JSON."""

import argparse
import hashlib
import json
import sys
import tarfile
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

MEMBER = "home/xxserver-snapshot/payload/bin/org-schema.json"
KINDS = ("marker", "scalar", "array", "string", "list")


@dataclass(frozen=True)
class OrgField:
    id: int
    name: str
    kind: str
    width: int | None
    capacity: int | None = None
    unit: str | None = None
    unit_size: int | None = None
    key_width: int | None = None
    key_offset: int | None = None
    unit_members: tuple[tuple[str, int], ...] = ()

    def as_dict(self):
        result = {"id": self.id, "name": self.name, "kind": self.kind, "width": self.width}
        if self.kind == "array":
            result["capacity"] = self.capacity
        if self.kind == "list":
            result.update(unit=self.unit, unit_size=self.unit_size, key_width=self.key_width,
                          key_offset=self.key_offset,
                          unit_members=[{"name": name, "offset": offset} for name, offset in self.unit_members])
        return result


@dataclass(frozen=True)
class OrgSchema:
    source: str
    size_bytes: int
    sha256: str
    fields: Mapping[int, OrgField]

    def field(self, number: int) -> OrgField:
        if type(number) is not int:
            raise TypeError("field number must be an integer")
        try:
            return self.fields[number]
        except KeyError:
            raise KeyError(f"unknown organization field {number}") from None

    def summary(self):
        return {"source": self.source, "sha256": self.sha256, "size_bytes": self.size_bytes,
                "field_count": len(self.fields), "field_ids": sorted(self.fields),
                "kind_counts": dict(sorted(Counter(f.kind for f in self.fields.values()).items()))}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate schema key: {key}")
        result[key] = value
    return result


def _integer(record, name, minimum=0):
    value = record.get(name)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _text(record, key):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be nonempty text")
    return value


def _field(number, spec):
    if not isinstance(spec, dict):
        raise ValueError("field definition must be an object")
    name, kind = _text(spec, "name"), _text(spec, "kind")
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    if kind == "list":
        width = _integer(spec, "width") if "width" in spec else None
        size = _integer(spec, "unit_size", 1)
        key_offset = _integer(spec, "key_offset")
        key_width = _integer(spec, "key_width", 1)
        if key_offset + key_width > size:
            raise ValueError("list key extends beyond its unit")
        pairs = spec.get("unit_members")
        if not isinstance(pairs, list):
            raise ValueError("unit_members must be an array")
        members = []
        for part in pairs:
            if (not isinstance(part, list) or len(part) != 2 or not isinstance(part[0], str)
                    or not part[0] or type(part[1]) is not int or not 0 <= part[1] < size):
                raise ValueError("unit member requires a name and an offset within the unit")
            members.append((part[0], part[1]))
        return OrgField(number, name, kind, width, unit=_text(spec, "unit"), unit_size=size,
                        key_offset=key_offset, key_width=key_width, unit_members=tuple(members))
    width = _integer(spec, "width", 1 if kind in {"scalar", "array"} else 0)
    capacity = _integer(spec, "capacity", 1) if kind == "array" else None
    return OrgField(number, name, kind, width, capacity)


def _read(source):
    if source.suffix.lower() == ".json":
        return source.read_bytes(), str(source)
    with tarfile.open(source, "r|*") as archive:
        for member in archive:
            if member.name != MEMBER:
                continue
            if not member.isfile():
                raise ValueError(f"expected a regular schema member at {MEMBER}")
            with archive.extractfile(member) as stream:
                return stream.read(), f"{source}!/{MEMBER}"
    raise FileNotFoundError(f"{MEMBER} in {source}")


def load_schema(source: str | Path) -> OrgSchema:
    """Load an integer-keyed, read-only organization dictionary."""
    raw, origin = _read(Path(source))
    metadata = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(metadata, dict) or not metadata:
        raise ValueError("organization schema must be a nonempty JSON object")
    fields, names = {}, set()
    for key, spec in metadata.items():
        try:
            number = int(key, 10)
            if number < 0 or number in fields:
                raise ValueError("negative or duplicate integer field number")
            field = _field(number, spec)
            if field.name in names:
                raise ValueError("duplicate field name")
        except ValueError as exc:
            raise ValueError(f"field {key!r}: {exc}") from exc
        fields[number] = field
        names.add(field.name)
    return OrgSchema(origin, len(raw), hashlib.sha256(raw).hexdigest(), MappingProxyType(fields))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Recovery tar archive or a standalone org-schema.json")
    parser.add_argument("field", type=int, nargs="*", help="Field IDs; omit to print the dictionary summary")
    args = parser.parse_args()
    try:
        schema = load_schema(args.source)
        result = [schema.field(i).as_dict() for i in args.field] if args.field else schema.summary()
    except (ValueError, OSError, KeyError, tarfile.TarError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
