"""Inspect a small allowlist of xxsrv.ini options from the recovery archive."""

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path

PAYLOAD = "home/xxserver-snapshot/payload/"
INI_MEMBER = PAYLOAD + "runtime/all/xxsrv.ini"
FIELDS = {
    ("localsrv", "enabled"): "boolean",
    ("dbi", "enabled"): "boolean",
    ("dbi", "nodb"): "boolean",
    ("stubs", "enabled"): "boolean",
    ("stubs", "glogger_count"): "integer",
}
TRUE = frozenset(("1", "y", "on", "yes", "true"))
FALSE = frozenset(("0", "n", "no", "off", "false"))
# Unicode White_Space used by Go strings.TrimSpace.
GO_SPACE = "\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"


def read_members(archive, wanted):
    """Read only exact, requested regular members, without extracting to disk."""
    wanted = set(wanted)
    found = {}
    with tarfile.open(archive, "r|gz") as tree:
        for member in tree:
            if member.name not in wanted:
                continue
            if not member.isfile() or member.name in found:
                raise ValueError("unexpected type or duplicate requested archive member")
            with tree.extractfile(member) as stream:
                found[member.name] = stream.read()
        if set(found) != wanted:
            raise FileNotFoundError("a required archive member is missing")
    return found


def _assignments(raw):
    """Yield assignment locations, retaining values only for allowlisted fields."""
    section = ""
    # Split on LF only; splitlines would also consume non-LF Unicode line separators.
    for number, source in enumerate(raw.decode("utf-8", errors="replace").split("\n"), 1):
        line = source.strip(GO_SPACE)
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip(GO_SPACE).lower()
            continue
        key, delimiter, value = line.partition("=")
        if not delimiter:
            # Go's own error includes the assignment text. Omit it here.
            raise ValueError(f"line {number}: expected assignment")
        key = key.strip(GO_SPACE).lower()
        yield number, section, key, value.strip(GO_SPACE) if (section, key) in FIELDS else None


def convert(text, kind):
    if kind == "boolean":
        lowered = text.lower()
        if lowered in TRUE:
            return True
        if lowered in FALSE:
            return False
        raise ValueError("invalid boolean")
    if re.fullmatch(r"[+-]?[0-9]+", text) is None:
        raise ValueError("invalid signed decimal integer")
    value = int(text, 10)
    if not -(1 << 63) <= value < 1 << 63:
        raise ValueError("integer outside the amd64 range")
    return value


def inspect_ini(raw):
    """Return typed values for the allowlist only; no defaults or flag application."""
    selected = {}
    for line, section, key, value in _assignments(raw):
        if (section, key) in FIELDS:
            selected[(section, key)] = line, value

    settings = {}
    for (section, key), kind in FIELDS.items():
        name = f"{section}.{key}"
        if (section, key) not in selected:
            settings[name] = {"kind": kind, "status": "absent"}
            continue
        line, text = selected[(section, key)]
        if not text:
            settings[name] = {"line": line, "kind": kind, "status": "blank"}
            continue
        try:
            value = convert(text, kind)
        except ValueError:
            # Do not include potentially sensitive raw text even in a bad public field.
            error = "invalid boolean" if kind == "boolean" else "invalid amd64 signed decimal integer"
            raise ValueError(f"line {line}: {name}: {error}") from None
        settings[name] = {"line": line, "kind": kind, "status": "declared", "value": value}
    return settings


def load_config(source):
    source = Path(source)
    if source.suffix.lower() == ".ini":
        raw = source.read_bytes()
        origin = str(source)
    else:
        raw = read_members(source, [INI_MEMBER])[INI_MEMBER]
        origin = f"{source}!/{INI_MEMBER}"
    return {"source": origin, "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "declared_options": inspect_ini(raw)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Recovery tar archive or stand-alone xxsrv.ini")
    args = parser.parse_args()
    try:
        result = load_config(args.source)
    except (ValueError, OSError, tarfile.TarError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
