"""Read the named startup registration and locate its referenced assets."""

from dataclasses import asdict, dataclass, replace
from types import MappingProxyType

from read_table import parse_int, resource_path
from resource_mount import describe_member
from text_resources import load_tsv

CONFIG_PATH = "server/script_excel/interlocution/config.txt"


@dataclass(frozen=True)
class InterlocutionRow:
    line_1based: int
    type: int
    file_path: str
    string_parameter_path: str | None
    integer_parameters_raw_columns_3_to_16: tuple[str, ...]


def _member_description(member):
    return {**describe_member(member), "root_block": member.root_block}


def _reference(resources, path, *, probe):
    try:
        normalized = resource_path(path)
        if not normalized.startswith("mb/"):
            raise ValueError("expected main resource namespace")
    except ValueError:
        return {"status": "invalid_reference"}
    if not probe:
        return {"status": "not_attempted"}
    try:
        member = resources.read("mb", normalized[3:])
    except FileNotFoundError:
        return {"status": "missing"}
    except (OSError, ValueError):
        return {"status": "read_error"}
    return {"status": "located", "source": _member_description(member)}


@dataclass(frozen=True)
class InterlocutionStartup:
    status: str
    source: dict | None = None
    rows: tuple[InterlocutionRow, ...] = ()
    references: MappingProxyType | None = None
    rejected_rows: tuple[dict, ...] = ()

    @classmethod
    def load(cls, resources, *, locate_references=True):
        try:
            member = resources.read("mb", CONFIG_PATH)
        except FileNotFoundError:
            return cls("missing")
        except (OSError, ValueError):
            return cls("read_error")
        source = _member_description(member)
        try:
            table = load_tsv(member.data, "gb18030")
        except ValueError:
            return cls("invalid_config", source)

        rows, rejected = [], []
        for record in table.records[1:]:
            cells = record.cells
            try:
                if len(cells) != 17 or not cells[1]:
                    raise ValueError("expected 17 columns and a file path")
                kind = parse_int(cells[0])
                if not 0 <= kind <= 4:
                    raise ValueError("registration type outside 0–4")
                for raw in cells[3:]:
                    if raw:
                        parse_int(raw)
            except ValueError as exc:
                rejected.append({"line": record.first_line, "reason": str(exc)})
                continue
            row = InterlocutionRow(record.first_line, kind, cells[1], cells[2] or None, cells[3:])
            rows.append(row)
        status = "partial" if rejected else ("loaded" if rows else "empty")
        result = cls(status, source, tuple(rows), rejected_rows=tuple(rejected))
        return result.locate_references(resources) if locate_references else result

    def locate_references(self, resources, opened=None):
        """Report direct references, reusing metadata from earlier named reads."""
        resolved = {}
        for item in opened or ():
            path = item.get("path")
            if path is None:
                continue
            if "source" in item:
                resolved[path] = {"status": "located", "source": item["source"]}
            elif item["status"] in ("missing", "read_error"):
                resolved[path] = {"status": item["status"]}
        paths = dict.fromkeys(path for row in self.rows
                              for path in (row.file_path, row.string_parameter_path) if path)
        references = {path: resolved[path] if path in resolved else _reference(resources, path, probe=opened is None)
                      for path in paths}
        status = "partial" if any(item["status"] != "located" for item in references.values()) else self.status
        return replace(self, status=status, references=MappingProxyType(references))

    def summary(self):
        return {"path": f"mb/{CONFIG_PATH}", "status": self.status, "source": self.source,
                "registration_count": len(self.rows), "registrations": [asdict(row) for row in self.rows],
                "references": dict(self.references or {}), "rejected_rows": self.rejected_rows}
