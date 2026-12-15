"""Verify the packaged auxiliary service readers in a data-only installation."""

import argparse
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_resource_app import ISOLATED_PYTHON, build_release, check


PAYLOAD = "home/xxserver-snapshot/payload/"
GMS = "runtime/xx/ITC/bin/"
GATEWAY = "runtime/xx/shm/"
GMS_FILES = [GMS + name for name in ("XGMS/gms_cfg.txt", "cmncfg.txt", "defstr.txt", "gsdbcfg.txt")]
GATEWAY_FILES = [GATEWAY + name for name in ("XCLS2/cls2_cfg1.txt", "cmncfg.txt", "XCLS2/cls2_cfg_cmn.txt")]
INPUTS = {
    **dict.fromkeys(GMS_FILES),
    **dict(zip(GATEWAY_FILES, (
        "8e076ad6a714d1dcbc40672047361ef6b5f2d34d34eb2ecbb9dd3b2523ba808f",
        "7b971f81b1221687e56939a9bc26dd80a903c6d343aa4d063cf47a2faa081117",
        "6cc2999d68a6e30c2c5d588106bf1845e2b14d968c3be2ed47eb531d68dc5012",
    ), strict=True)),
    GMS + "defstr.txt": "ffd10b9d16d7210a1fabe8d1288c9a4b11566f2dc6979010262d389bbfbc709e",
    "runtime/all/xxsrv.ini": "735980c30a0ba621f503055c4bcb86a63488832020525955771fb66b73e9bf8b",
    "bin/org-schema.json": "41e5b7bc977d18e1b4ad5e4ac507c6206d427d1120e06c99eb35889aebb8f378",
}


def fixture(original, archive, directory):
    found = set()
    with tarfile.open(original, "r|gz") as src, tarfile.open(archive, "w:gz") as dst:
        for member in src:
            if not member.name.startswith(PAYLOAD):
                continue
            path = member.name.removeprefix(PAYLOAD)
            if path not in INPUTS:
                continue
            check(member.isfile() and path not in found, f"invalid fixture input {path}")
            with src.extractfile(member) as file:
                raw = file.read()
            expected = INPUTS[path]
            check(expected is None or sha256(raw).hexdigest() == expected, f"archive fingerprint changed: {path}")
            copied = tarfile.TarInfo(member.name)
            copied.size = len(raw)
            dst.addfile(copied, io.BytesIO(raw))
            physical = directory / path
            physical.parent.mkdir(parents=True, exist_ok=True)
            physical.write_bytes(raw)
            found.add(path)
    check(found == INPUTS.keys(), "incomplete auxiliary service fixture")


def verify_report(report, expected_org):
    services = report["services"]
    check(set(services) == {"gms", "gateway", "backend", "org"}, "auxiliary service coverage")
    gms, gateway, backend, org = (services[key] for key in ("gms", "gateway", "backend", "org"))
    plugins = ("GSMEM", "GMSGamePlay", "GSDB", "GMLS", "LIS", "TTYVerifyCodeClient", "GMSMainStructure", "TTYAntiHacker")
    check(gms["files"] == GMS_FILES and gms["entry"] == GMS_FILES[0]
          and [item["value"] for item in gms["plugins"]] == [f"0, ./{name}_d.so, {name}_Create" for name in plugins]
          and [item["line"] for item in gms["plugins"]] == [20, 22, 24, 26, 28, 30, 32, 35]
          and [(row["line"], row["definition_line"], row["definition_path"]) for row in gms["text_references"]]
          == [(line, line - 92, GMS + "defstr.txt") for line in range(113, 117)], "management startup sources")
    check(gateway["entry"] == GATEWAY_FILES[0] and gateway["files"] == GATEWAY_FILES
          and [(row["line"], row["value"]) for row in gateway["includes"]] == list(zip((1, 7), GATEWAY_FILES[1:]))
          and not gateway["plugins"] and gateway["explicit_resource_root"] is None
          and gateway["cfgext"]["line"] == 195 and gateway["cfgext"]["value"] == "_d", "gateway startup")
    expected_backend = {
        "localsrv.enabled": (48, True), "dbi.enabled": (70, True), "dbi.nodb": (77, False),
        "stubs.enabled": (95, True), "stubs.glogger_count": (99, 15),
    }
    options = backend["declared_options"]
    check(set(backend) == {"source", "size_bytes", "sha256", "declared_options"}
          and backend["sha256"] == INPUTS["runtime/all/xxsrv.ini"]
          and {key: (row["line"], row["value"]) for key, row in options.items()} == expected_backend
          and all(set(row) == {"kind", "line", "status", "value"} and row["status"] == "declared" for row in options.values()),
          "backend declared options and output allowlist")
    expected_fields = []
    for key, original in expected_org.items():
        number = int(key)
        field = {"id": number, "name": original["name"], "kind": original["kind"], "width": original.get("width")}
        if original["kind"] == "array":
            field["capacity"] = original["capacity"]
        if original["kind"] == "list":
            field.update({name: original[name] for name in ("unit", "unit_size", "key_width", "key_offset")})
            field["unit_members"] = [{"name": name, "offset": offset} for name, offset in original["unit_members"]]
        expected_fields.append(field)
    check(org["sha256"] == INPUTS["bin/org-schema.json"] and org["field_ids"] == list(range(45))
          and org["fields"] == sorted(expected_fields, key=lambda row: row["id"]), "organization field dictionary")
    return {"gms_plugins": len(plugins), "gms_text_references": len(gms["text_references"]),
            "gateway_configuration_files": len(gateway["files"]), "backend_options": len(options), "org_fields": len(org["fields"])}


def verify(original):
    with TemporaryDirectory(prefix="service-static-inputs-") as temporary:
        root = Path(temporary)
        archive, directory, release = root / "data.tar.gz", root / "payload", root / "service-static-inputs.pyz"
        fixture(original, archive, directory)
        package = build_release(release, root / "repeat.pyz")
        schema = json.loads((directory / "bin/org-schema.json").read_bytes())
        normalized = []
        for source in (archive, directory):
            argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, source.name, "service-resources"]
            report = json.loads(subprocess.check_output(argv, cwd=root, timeout=150))
            counts = verify_report(report, schema)
            for key in ("backend", "org"):
                report["services"][key].pop("source")
            normalized.append(report)
        check(normalized[0] == normalized[1], "archive and payload results differ after source normalization")
    return {"passed": True, "inputs": len(INPUTS), "release": package, "counts": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
