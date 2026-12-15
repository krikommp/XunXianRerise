"""Read table metadata from the recovery mysqldump without exporting stored values."""

from collections import Counter
import gzip
from hashlib import sha256
import re
import tarfile


MEMBER = "home/xxserver-snapshot/database/business.sql.gz"
IDENTIFIER = rb"`([A-Za-z0-9_$]+)`"
USE = re.compile(rb"USE\s+" + IDENTIFIER + rb"\s*;", re.I)
TABLE = re.compile(rb"CREATE\s+TABLE\s+" + IDENTIFIER + rb"\s*\(", re.I)
COLUMN = re.compile(IDENTIFIER + rb"\s+([a-z][a-z0-9_]*)(\([0-9 ,]+\))?", re.I)
INDEX = re.compile(rb"(?:PRIMARY\s+KEY|(UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?(?:KEY|INDEX)\s+" + IDENTIFIER + rb")\s*\((.*)\)", re.I)
FOREIGN = re.compile(rb"CONSTRAINT\s+" + IDENTIFIER + rb"\s+FOREIGN\s+KEY\s*\((.*?)\)\s+REFERENCES\s+"
                     + IDENTIFIER + rb"\s*\((.*?)\)", re.I)
KEY_PART = re.compile(IDENTIFIER + rb"(?:\s*\(([0-9]+)\))?(?:\s+(ASC|DESC))?", re.I)
ENGINE = re.compile(rb"\bENGINE\s*=\s*([a-z0-9_]+)", re.I)
CHARSET = re.compile(rb"\b(?:DEFAULT\s+)?CHARSET\s*=\s*([a-z0-9_]+)", re.I)
CHUNK = 64 * 1024


def _name(raw):
    return raw.decode("ascii")


def _key_parts(raw, line):
    parts = []
    for item in raw.split(b","):
        field = KEY_PART.fullmatch(item.strip())
        if field is None:
            raise ValueError(f"line {line}: unsupported index column")
        name, prefix, direction = field.groups()
        parts.append({"column": _name(name), "prefix": int(prefix) if prefix else None,
                      "direction": _name(direction.upper()) if direction else None})
    return parts


def _append_definition(table, text, line):
    column = COLUMN.match(text)
    if column:
        name, kind, arguments = column.groups()
        modifiers = re.split(rb"\s+(?:DEFAULT|COMMENT|GENERATED|CHECK)\b", text[column.end():], maxsplit=1,
                             flags=re.I)[0].upper()
        table["columns"].append({
            "name": _name(name), "type": _name(kind.lower()),
            "type_parameters": [int(value) for value in arguments[1:-1].split(b",")] if arguments else [],
            "nullable": re.search(rb"\bNOT\s+NULL\b", modifiers) is None,
            "unsigned": re.search(rb"\bUNSIGNED\b", modifiers) is not None,
            "auto_increment": re.search(rb"\bAUTO_INCREMENT\b", modifiers) is not None,
        })
        return
    index = INDEX.match(text)
    if index:
        mode, name, columns = index.groups()
        label = (mode.strip().decode("ascii").lower() if mode else "index") if name else "primary"
        table["indexes"].append({"kind": label, "name": _name(name) if name else "PRIMARY",
                                 "columns": _key_parts(columns, line)})
        return
    foreign = FOREIGN.match(text)
    if foreign:
        name, local, target, referenced = foreign.groups()
        table["foreign_keys"].append({"name": _name(name), "columns": _key_parts(local, line),
                                      "referenced_table": _name(target), "referenced_columns": _key_parts(referenced, line)})
        return
    raise ValueError(f"line {line}: unsupported CREATE TABLE definition")


def read_dump_tables(lines):
    database = None
    table = None
    delimiter = b";"
    seen = set()
    for line, source in enumerate(lines, 1):
        text = source.strip()
        if text.upper().startswith(b"DELIMITER "):
            if table is not None:
                raise ValueError(f"line {line}: delimiter changed within a table definition")
            delimiter = text.split(None, 1)[1].strip()
            continue
        if delimiter != b";":
            continue
        if table is not None:
            if text.startswith(b")"):
                engine = ENGINE.search(text)
                charset = CHARSET.search(text)
                table["engine"] = _name(engine[1]) if engine else None
                table["charset"] = _name(charset[1]) if charset else None
                yield table
                table = None
            else:
                _append_definition(table, text, line)
            continue
        use = USE.fullmatch(text)
        if use:
            database = _name(use[1])
        elif text.upper().startswith(b"CREATE TABLE "):
            start = TABLE.fullmatch(text)
            if start is None or database is None:
                raise ValueError(f"line {line}: unsupported CREATE TABLE header")
            name = _name(start[1])
            key = database, name
            if key in seen:
                raise ValueError(f"line {line}: repeated table definition")
            seen.add(key)
            table = {"database": database, "table": name, "line": line, "columns": [], "indexes": [], "foreign_keys": []}
    if table is not None or delimiter != b";":
        raise ValueError("SQL dump ended within a table definition or routine block")


def _physical_lines(stream):
    """Preserve physical line numbers without retaining arbitrarily large row statements."""
    while prefix := stream.readline(CHUNK):
        if len(prefix) == CHUNK and not prefix.endswith(b"\n"):
            while tail := stream.readline(CHUNK):
                if tail.endswith(b"\n"):
                    break
            if prefix.lstrip().upper().startswith((b"INSERT ", b"REPLACE ")):
                yield b""
                continue
            raise ValueError("oversized SQL line outside an INSERT or REPLACE statement")
        yield prefix


class _HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = sha256()

    def read(self, size=-1):
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def audit_database_schema(archive, *, database=None, table=None):
    counts = Counter()
    matches = []
    source = None
    with tarfile.open(archive, "r|gz") as snapshot:
        for member in snapshot:
            if member.name != MEMBER:
                continue
            if source is not None or not member.isfile():
                raise ValueError("database schema input must be a unique regular archive member")
            with snapshot.extractfile(member) as inner:
                raw = _HashingReader(inner)
                with gzip.GzipFile(fileobj=raw) as dump:
                    for definition in read_dump_tables(_physical_lines(dump)):
                        counts[definition["database"]] += 1
                        if (database is None or definition["database"] == database) and (table is None or definition["table"] == table):
                            matches.append(definition)
                source = {"path": member.name, "size_bytes": member.size, "sha256": raw.digest.hexdigest()}
    if source is None:
        raise FileNotFoundError("database schema input is missing from the recovery archive")
    return {"scope": "offline_mysql_dump_table_schema", "source": source,
            "database_counts": dict(sorted(counts.items())), "table_count": sum(counts.values()), "tables": matches}
