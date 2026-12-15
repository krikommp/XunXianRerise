"""Map the recovery payload's startup configuration to an offline world mount."""

import posixpath
import sys
from dataclasses import asdict
from pathlib import Path, PurePosixPath

from resource_mount import WorldResources
from text_resources import DEFAULT_CHARACTER_ENCODING

CONFIG_DIR = Path(__file__).resolve().parent.parent / "startup-config"
if Path(__file__).is_file() and CONFIG_DIR.is_dir():
    sys.path.insert(0, str(CONFIG_DIR))
from startup_config import DEFAULT_ENTRY, GMS_ENTRY, PAYLOAD, load_startup_config

TRADE_ENTRY = str(PurePosixPath(DEFAULT_ENTRY).with_name("gzs_cfg9.txt"))
WORLD_ENTRIES = {"world": DEFAULT_ENTRY, "trade": TRADE_ENTRY}
SERVICE_ENTRIES = {**WORLD_ENTRIES, "gms": GMS_ENTRY}


def configured_root(config, *, entry=DEFAULT_ENTRY):
    # Both launch entries sit beside XGZS_d. InitPublicDir
    # takes the parent of the executable directory when szResPath is unset.
    value = config.resource_root
    if value is None or not value.value:
        return str(PurePosixPath(entry).parents[1]), "executable_directory_parent"
    path = PurePosixPath(posixpath.normpath(value.value))
    if not path.is_absolute():
        raise ValueError(f"relative szResPath requires a verified working directory: {value.path}:{value.line}")
    try:
        relative = path.relative_to("/opt/xxserver")
    except ValueError:
        raise ValueError("szResPath refers to a location outside the recovery payload") from None
    if relative == PurePosixPath("."):
        raise ValueError("szResPath refers to the entire recovery payload")
    return relative.as_posix(), "ServerSet.szResPath"


def configuration_summary(config, *, entry=DEFAULT_ENTRY):
    result = {"entry": entry, "files": list(config.files),
              "includes": [asdict(item) for item in config.includes],
              "plugins": [asdict(item) for item in config.plugins],
              "cfgext": asdict(config.cfgext) if config.cfgext else None}
    if entry == GMS_ENTRY:
        result["text_references"] = [asdict(item) for item in config.gms_text_references]
    else:
        root, origin = configured_root(config, entry=entry)
        charset = config.character_encoding
        result.update(resource_root_setting=asdict(config.resource_root) if config.resource_root else None,
                      world_root_in_payload=root, root_source=origin,
                      server_type_settings=[asdict(setting) for setting in config.server_type_settings],
                      server_index_settings=[asdict(setting) for setting in config.server_index_settings],
                      character_encoding=charset.value if charset and charset.value else DEFAULT_CHARACTER_ENCODING,
                      character_encoding_setting=asdict(charset) if charset else None)
    return result


def open_configured_world(source, namespaces, *, service="world"):
    source = Path(source).resolve()
    entry = WORLD_ENTRIES[service]
    summary = configuration_summary(load_startup_config(source, entry=entry), entry=entry)
    root = summary["world_root_in_payload"]
    if source.is_dir():
        physical = (source / root).resolve()
        if not physical.is_relative_to(source) or not physical.is_dir():
            raise ValueError(f"world directory unavailable under payload: {root}")
        mount = WorldResources(physical, namespaces)
    else:
        mount = WorldResources(source, namespaces, archive_prefix=PAYLOAD + root)
    return mount, summary
