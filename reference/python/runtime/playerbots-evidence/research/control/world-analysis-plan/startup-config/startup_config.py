"""Read host startup config sources and expose only resource-related settings."""

import posixpath
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path


PAYLOAD = "home/xxserver-snapshot/payload/"
DEFAULT_ENTRY = "runtime/xx/shm/TTYGZS/debugS/gzs_cfg1.txt"
GMS_ENTRY = "runtime/xx/ITC/bin/XGMS/gms_cfg.txt"
GMS_TEXT_MACROS = {
    "szTTY_MSGFROM_STOREBUY": "STR_GMS_szTTY_MSGFROM_STOREBUY",
    "szTTY_MSGFROM_LOTTERY": "STR_GMS_szTTY_MSGFROM_LOTTERY",
    "szTTY_MSGFROM_POINTDEAL": "STR_GMS_szTTY_MSGFROM_POINTDEAL",
    "szTTY_DEAL_FAIL_TITLE": "STR_GMS_szTTY_DEAL_FAIL_TITLE",
}
VARIABLE = re.compile(r"\$\((\w+)\)")
SECTION = re.compile(r"([A-Za-z_]\w*)\s*(\{)?$")


class ConfigError(ValueError):
    def __init__(self, code, path, line=0, target=None):
        # Raw config lines may carry credentials.
        super().__init__(f"{path}:{line}: {code}" + (f" ({target})" if target else ""))
        self.code, self.path, self.line = code, path, line
        self.target = target


@dataclass(frozen=True)
class ConfigValue:
    path: str
    line: int
    raw: str
    value: str


@dataclass(frozen=True)
class GmsTextReference:
    field: str
    macro: str
    path: str
    line: int
    definition_path: str
    definition_line: int


@dataclass(frozen=True)
class StartupConfig:
    files: tuple[str, ...]
    includes: tuple[ConfigValue, ...]
    plugins: tuple[ConfigValue, ...]
    resource_root: ConfigValue | None
    cfgext: ConfigValue | None
    gms_text_references: tuple[GmsTextReference, ...] = ()
    character_encoding: ConfigValue | None = None
    server_type_settings: tuple[ConfigValue, ...] = ()
    server_index_settings: tuple[ConfigValue, ...] = ()


def _relative(parent, name, line):
    path = posixpath.normpath(posixpath.join(posixpath.dirname(parent), name))
    if (not name or path in (".", "..") or path.startswith(("/", "../"))
            or any(ch in name for ch in ("\\", ":", "\0"))):
        raise ConfigError("invalid_config_path", parent, line)
    return path


def parse_startup_config(entry, read):
    """Parse active directives from read(payload_relative_path) -> bytes.

    Values returned are limited to include paths, PlugIn.DLL, CFGEXT and
    ServerSet.szResPath, szCharSet, iSvrType and GZS.nSvrIdx. The four known GMS text references expose source
    locations only. Unrelated assignments and macro values stay private.
    """
    files, includes, plugins = [], [], []
    server_types, server_indices = [], []
    text_definitions, text_references = {}, []
    macros = {}
    cfgext = resource_root = character_encoding = None

    def expand(value, path, line, visiting=()):
        def resolve(match):
            name = match[1]
            if name in visiting:
                raise ConfigError("variable_cycle", path, line)
            if name not in macros:
                raise ConfigError("undefined_variable", path, line)
            return expand(macros[name], path, line, (*visiting, name))
        return VARIABLE.sub(resolve, value)

    def visit(path, stack=(), sections=(), origin=None):
        nonlocal cfgext, resource_root, character_encoding
        site = origin or (path, 0)
        if path in stack:
            raise ConfigError("include_cycle", *site, target=path)
        try:
            data = read(path)
        except FileNotFoundError:
            raise ConfigError("missing_config", *site, target=path) from None
        try:
            encoding = "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "gb18030"
            source = data.decode(encoding)
        except UnicodeDecodeError:
            raise ConfigError("invalid_config_encoding", path) from None
        files.append(path)
        scopes = list(sections)
        pending = None
        conditions = []
        active = True
        for number, original in enumerate(source.splitlines(), 1):
            line = original.strip()
            if not line or line.startswith("//"):
                continue
            if line.startswith("#"):
                parts = line.split(maxsplit=1)
                directive, arg = parts[0], parts[1] if len(parts) == 2 else ""
                if directive in ("#ifdef", "#ifndef"):
                    if not arg.isidentifier():
                        raise ConfigError("invalid_conditional", path, number)
                    branch = (arg in macros) == (directive == "#ifdef")
                    conditions.append((active, branch, False))
                    active = active and branch
                elif directive == "#else":
                    if arg or not conditions or conditions[-1][2]:
                        raise ConfigError("unexpected_else", path, number)
                    parent, branch, _ = conditions[-1]
                    conditions[-1] = parent, branch, True
                    active = parent and not branch
                elif directive == "#endif":
                    if arg or not conditions:
                        raise ConfigError("unexpected_endif", path, number)
                    active = conditions.pop()[0]
                elif directive not in ("#define", "#include"):
                    raise ConfigError("unsupported_directive", path, number)
                elif active and directive == "#define":
                    fields = arg.split(maxsplit=1)
                    if not fields or not fields[0].isidentifier():
                        raise ConfigError("invalid_definition", path, number)
                    name, value = fields[0], fields[1] if len(fields) == 2 else ""
                    macros[name] = value
                    if name == "CFGEXT":
                        cfgext = (path, number, value)
                    elif name in GMS_TEXT_MACROS.values():
                        text_definitions[name] = (path, number)
                elif active:
                    name = expand(arg, path, number)
                    if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
                        name = name[1:-1]
                    target = _relative(path, name, number)
                    includes.append(ConfigValue(path, number, arg, target))
                    visit(target, (*stack, path), tuple(scopes), (path, number))
                continue

            if not active:
                continue
            if line == "{":
                if pending is None:
                    raise ConfigError("unnamed_section", path, number)
                scopes.append(pending)
                pending = None
            elif line == "}":
                if pending or len(scopes) <= len(sections):
                    raise ConfigError("unexpected_section_end", path, number)
                scopes.pop()
            elif match := SECTION.fullmatch(line):
                if pending:
                    raise ConfigError("missing_section_start", path, number)
                if match[2]:
                    scopes.append(match[1])
                else:
                    pending = match[1]
            else:
                name, equal, value = line.partition("=")
                key = (tuple(scopes), name.strip())
                if equal and key[0] == ("GMSGamePlay",) and key[1] in GMS_TEXT_MACROS:
                    macro = GMS_TEXT_MACROS[key[1]]
                    if value.strip() != f"$({macro})":
                        raise ConfigError("unsupported_gms_text_reference", path, number)
                    if macro not in text_definitions:
                        raise ConfigError("undefined_variable", path, number)
                    text_references.append(GmsTextReference(key[1], macro, path, number,
                                                            *text_definitions[macro]))
                elif equal and key in ((("ServerSet",), "iSvrType"), (("GZS",), "nSvrIdx")):
                    raw = value.split("//", 1)[0].strip()
                    try:
                        resolved = expand(raw, path, number)
                    except ConfigError:
                        resolved = raw
                    setting = ConfigValue(path, number, raw, resolved)
                    settings = server_types if key[1] == "iSvrType" else server_indices
                    settings.append(setting)
                elif equal and key in ((("PlugIn",), "DLL"), (("ServerSet",), "szResPath"), (("ServerSet",), "szCharSet")):
                    raw = value.strip()
                    setting = ConfigValue(path, number, raw, expand(raw, path, number))
                    if key[0] == ("PlugIn",):
                        plugins.append(setting)
                    elif key[1] == "szCharSet":
                        if character_encoding is not None:
                            raise ConfigError("ambiguous_character_encoding", path, number)
                        character_encoding = setting
                    else:
                        if resource_root is not None:
                            raise ConfigError("ambiguous_resource_root", path, number)
                        resource_root = setting
        if conditions or pending or len(scopes) != len(sections):
            raise ConfigError("unterminated_block", path, len(source.splitlines()))

    visit(_relative("", entry, 0))
    suffix = ConfigValue(*cfgext, expand(cfgext[2], cfgext[0], cfgext[1])) if cfgext else None
    return StartupConfig(tuple(files), tuple(includes), tuple(plugins), resource_root, suffix,
                         tuple(text_references), character_encoding, tuple(server_types), tuple(server_indices))


def load_startup_config(source, *, entry=DEFAULT_ENTRY):
    """Read the recovered tar.gz or an unpacked payload directory (contains runtime/)."""
    source = Path(source).resolve()
    if source.is_dir():
        def read(path):
            physical = (source / path).resolve()
            if not physical.is_relative_to(source):
                raise ConfigError("invalid_config_path", path)
            return physical.read_bytes()
        return parse_startup_config(entry, read)
    with tarfile.open(source, "r:gz") as arc:
        def read(path):
            try:
                member = arc.getmember(PAYLOAD + path)
            except KeyError:
                raise FileNotFoundError(path) from None
            if not member.isfile():
                raise ConfigError("not_regular_file", path)
            with arc.extractfile(member) as file:
                return file.read()
        return parse_startup_config(entry, read)


def load_gms_startup_config(source):
    """Read the GMS host configuration selected by the recovery launcher."""
    return load_startup_config(source, entry=GMS_ENTRY)
