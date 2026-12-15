"""Read script source and tabular world resources without a running game.

load_script and load_tsv retain the decoded text. load_refresh indexes verified
refresh layouts without collapsing duplicate keys or padding short rows.
parse_text_resource returns compact JSON-compatible inspection results.
"""

import codecs
import csv
import io
import posixpath
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# source_lex.py is the shared source scanner in research/control. It may also
# be placed alongside this module in a standalone distribution.
if Path(__file__).is_file():
    sys.path.append(str(Path(__file__).resolve().parent.parent.parent))
from source_lex import mask_comments

DEFAULT_CHARACTER_ENCODING = "GBK"
GOODCHAR_PATH = "etc/goodchar.txt"
STARTUP_WHITESPACE = b" \t\r\n"


@dataclass(frozen=True)
class CharacterTable:
    characters: frozenset[str]
    data_lines: int
    comment_lines: int

    def summary(self):
        return {"characters": len(self.characters), "data_lines": self.data_lines,
                "comment_lines": self.comment_lines}


@dataclass(frozen=True)
class WordList:
    rows: tuple[str, ...]

    @property
    def data_lines(self):
        return len(self.rows)

    def summary(self):
        return {"data_lines": self.data_lines, "distinct_words": len(set(self.rows))}


def decode_badword(raw, encoding=DEFAULT_CHARACTER_ENCODING):
    """Read the ordered text rows and retain duplicates for source comparison."""
    rows = []
    for physical in raw.split(b"\n"):
        line = physical.strip(STARTUP_WHITESPACE)
        if line and not line.startswith(b"//"):
            line = line.strip(b'"')
            if line:
                rows.append(line.decode(encoding, errors="strict"))
    return WordList(tuple(rows))


def decode_goodchar(raw, encoding=DEFAULT_CHARACTER_ENCODING):
    """Read the startup character table as a set after byte-level line filtering."""
    characters = set()
    data_lines = comment_lines = 0
    for physical in raw.split(b"\n"):
        line = physical.strip(STARTUP_WHITESPACE)
        if line.startswith(b"//"):
            comment_lines += 1
        elif line:
            characters.update(line.decode(encoding, errors="strict"))
            data_lines += 1
    return CharacterTable(frozenset(characters), data_lines, comment_lines)


@dataclass(frozen=True)
class DecodedText:
    text: str
    encoding: str


def decode_text(raw, encoding=None):
    """Use a BOM when present. Unmarked packaged text defaults to GB18030."""
    for markers, codec in (
        ((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE), "utf-32"),
        ((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE), "utf-16"),
        ((codecs.BOM_UTF8,), "utf-8-sig"),
    ):
        if raw.startswith(markers):
            return DecodedText(raw.decode(codec), codec)
    if encoding is not None:
        return DecodedText(raw.decode(encoding), encoding)
    if raw.isascii():
        return DecodedText(raw.decode("ascii"), "ascii")
    try:
        return DecodedText(raw.decode("gb18030"), "gb18030")
    except UnicodeDecodeError:
        return DecodedText(raw.decode("utf-8"), "utf-8")


@dataclass(frozen=True)
class ScriptInclude:
    line: int
    operand: str
    candidate: str | None


@dataclass(frozen=True)
class ScriptSource:
    text: str
    encoding: str
    includes: tuple[ScriptInclude, ...]


DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*include\b(.*)$")
# Some PixelScript units terminate the include directive with a semicolon.
LITERAL = re.compile(r'(?:"([^"]+)"|<([^>]+)>)[ \t]*;?')


def script_logical_lines(text):
    """Yield comment-masked logical rows and their first physical line numbers."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Splicing precedes comment removal: a continued // comment stays a comment.
    physical = text.split("\n")
    logical, lines, pending = [], [], []
    for i, line in enumerate(physical, 1):
        if not pending:
            lines.append(i)
        if line.endswith("\\") and i < len(physical):
            pending.append(line[:-1])
        else:
            pending.append(line)
            logical.append("".join(pending))
            pending.clear()
    return zip(lines, mask_comments("\n".join(logical)).split("\n"), strict=True)


def load_script(path, raw, encoding=None):
    """Find direct include operands across all branches, with physical lines."""
    decoded = decode_text(raw, encoding)
    includes = []
    for i, line in script_logical_lines(decoded.text):
        match = DIRECTIVE.match(line)
        if match is None:
            continue
        operand = match[1].strip()
        literal = LITERAL.fullmatch(operand)
        candidate = None
        if literal:
            name = (literal[1] or literal[2]).replace("\\", "/")
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
            if not (target.startswith(("/", "../")) or target == ".." or ":" in name):
                candidate = target
        includes.append(ScriptInclude(i, operand, candidate))
    return ScriptSource(decoded.text, decoded.encoding, tuple(includes))


@dataclass(frozen=True)
class TableRecord:
    first_line: int
    last_line: int
    cells: tuple[str, ...]


@dataclass(frozen=True)
class TextTable:
    text: str
    encoding: str
    records: tuple[TableRecord, ...]


def load_tsv(raw, encoding=None):
    """Read TSV records, retaining empty fields, blank records and source lines."""
    decoded = decode_text(raw, encoding)
    rows = csv.reader(io.StringIO(decoded.text, newline=""), delimiter="\t", strict=True)
    records = []
    start = 1
    try:
        for cells in rows:
            records.append(TableRecord(start, rows.line_num, tuple(cells)))
            start = rows.line_num + 1
    except csv.Error as exc:
        raise ValueError(f"invalid TSV record at lines {start}-{rows.line_num}: {exc}") from exc
    return TextTable(decoded.text, decoded.encoding, tuple(records))


@dataclass(frozen=True)
class RefreshTable:
    kind: str
    table: TextTable
    by_id: dict[int, tuple[TableRecord, ...]]
    unkeyed_lines: tuple[int, ...]


def refresh_kind(path, table):
    if not table.records:
        return None
    if path.startswith("server/area_refresh/"):
        kind = "npc-refresh"
    elif path.startswith("server/still_refresh/"):
        kind = "still-refresh"
    else:
        return None
    header = [s.strip() for s in table.records[0].cells[:8]]
    if (len(header) == 8 and header[0] in {"", "刷新ID"} and header[1] in {"别名", "脚本别名"}
            and header[2] == "角色ID" and header[6] == "数量"
            and header[7] in {"基准入口点", "基准入口点入口"}):
        return kind
    return None


def as_refresh(path, table):
    """Build the ID lookup from parsed records, or return None for other tables."""
    kind = refresh_kind(path, table)
    if kind is None:
        return None
    by_id = defaultdict(list)
    unkeyed = []
    for row in table.records[1:]:
        if not any(cell.strip() for cell in row.cells):
            continue
        key = row.cells[0].strip()
        if re.fullmatch(r"[+-]?[0-9]+", key):
            by_id[int(key)].append(row)
        else:
            unkeyed.append(row.first_line)
    return RefreshTable(kind, table, {k: tuple(v) for k, v in by_id.items()}, tuple(unkeyed))


def load_refresh(path, raw, encoding=None):
    refresh = as_refresh(path, load_tsv(raw, encoding))
    if refresh is None:
        raise ValueError(f"no recognized named refresh header: {path}")
    return refresh


def parse_text_resource(namespace, path, raw):
    """Return decoding and structural coverage; this does not compile scripts."""
    if namespace not in {"script", "mb", "dynamicmb", "dynamicpack"}:
        raise ValueError(f"unknown text resource namespace: {namespace}")
    ext = PurePosixPath(path).suffix.lower()
    stats = {}
    packaged_client_script = namespace == "dynamicpack" and path.startswith("client/script/")
    if (namespace == "script" or packaged_client_script) and ext in {".h", ".c"}:
        unit = load_script(path, raw)
        kind = "script-header" if ext == ".h" else "script-source"
        if packaged_client_script:
            kind = "client-" + kind
        uncertain = sum(entry.candidate is None for entry in unit.includes)
        stats.update(direct_includes=len(unit.includes), nonlocal_or_nonliteral_includes=uncertain)
        text, encoding = unit.text, unit.encoding
    elif namespace != "script" and ext == ".txt":
        table = load_tsv(raw)
        text, encoding = table.text, table.encoding
        refresh = as_refresh(path, table)
        kind = "table-index" if path == "index_list.txt" else "tsv" if "\t" in text else "text-lines"
        stats.update(records=len(table.records),
                     record_widths=dict(sorted(Counter(len(r.cells) for r in table.records).items())))
        uncertain = 0
        if refresh:
            kind = refresh.kind
            uncertain = len(refresh.unkeyed_lines)
            stats.update(distinct_ids=len(refresh.by_id), unkeyed_lines=list(refresh.unkeyed_lines),
                         duplicate_ids=sum(len(matches) > 1 for matches in refresh.by_id.values()))
    elif namespace == "script" and ext in {".dsp", ".dsw", ".vcproj"}:
        source = decode_text(raw)
        text, encoding, kind, uncertain = source.text, source.encoding, "project-text", 1
    else:
        return {"kind": "unrecognized", "status": "raw", "bytes": len(raw)}
    nul_count = text.count("\x00")
    return {"kind": kind, "status": "partial" if nul_count or uncertain else "parsed",
            "encoding": encoding, "nul_count": nul_count, **stats}
