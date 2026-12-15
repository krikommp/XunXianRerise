"""Read verified static inputs for services surrounding the world processes."""

from dataclasses import asdict
from pathlib import Path
import sys

from configured_world import configuration_summary
from startup_config import GMS_ENTRY, PAYLOAD, load_startup_config


CATALOG = Path(__file__).resolve().parent.parent.parent / "server-resource-catalog"
if Path(__file__).is_file():
    for name in ("backend-startup", "org-schema"):
        sys.path.insert(0, str(CATALOG / name))
from backend_ini import INI_MEMBER, load_config
from org_schema import MEMBER as ORG_MEMBER, load_schema


GATEWAY_ENTRY = "runtime/xx/shm/XCLS2/cls2_cfg1.txt"
STATIC_SERVICES = ("gms", "gateway", "backend", "org")


def _payload_file(source, member):
    if not source.is_dir():
        return source
    path = (source / member.removeprefix(PAYLOAD)).resolve()
    if not path.is_relative_to(source):
        raise ValueError("static input escapes the recovery payload")
    return path


def service_static_inputs(source, services=STATIC_SERVICES):
    source = Path(source).resolve()
    results = {}
    for service in services:
        if service == "gms":
            config = load_startup_config(source, entry=GMS_ENTRY)
            results[service] = configuration_summary(config, entry=GMS_ENTRY)
        elif service == "gateway":
            config = load_startup_config(source, entry=GATEWAY_ENTRY)
            results[service] = {
                "entry": GATEWAY_ENTRY, "files": list(config.files),
                "includes": [asdict(item) for item in config.includes], "plugins": [asdict(item) for item in config.plugins],
                "cfgext": asdict(config.cfgext) if config.cfgext else None,
                "explicit_resource_root": config.resource_root.value if config.resource_root else None,
            }
        elif service == "backend":
            results[service] = load_config(_payload_file(source, INI_MEMBER))
        elif service == "org":
            schema = load_schema(_payload_file(source, ORG_MEMBER))
            results[service] = {**schema.summary(), "fields": [schema.field(key).as_dict() for key in sorted(schema.fields)]}
        else:
            raise ValueError(f"unknown service: {service}")
    return {"scope": "offline_service_static_inputs", "services": results}
