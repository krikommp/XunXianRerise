"""Run the basic offline resource acceptance suites against one archive and release."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import file_digest
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_configured_boot
import verify_configured_on_demand
import verify_database_schema
import verify_mark_region_inventory
import verify_mesh_logic_inventory
import verify_scene_input_audit
import verify_script_source_inventory
import verify_service_static_inputs
from verify_configured_scenes import ENTRIES
from verify_resource_app import ISOLATED_PYTHON, build_release, check


INVENTORIES = {
    "script-source-inventory": verify_script_source_inventory.verify,
    "mark-region-inventory": verify_mark_region_inventory.verify,
    "mesh-logic-inventory": verify_mesh_logic_inventory.verify,
    "scene-input-audit": verify_scene_input_audit.verify,
}


def verify_inventories(archive, release, package):
    checks = {}
    for command, compare in INVENTORIES.items():
        print(f"Checking {command} on both configured lines", file=sys.stderr, flush=True)
        reports = []
        for service in ENTRIES:
            args = [*ISOLATED_PYTHON, "-X", "utf8", release.name, str(archive), command, "--from-config",
                    "--service", service]
            process = subprocess.run(args, cwd=release.parent, capture_output=True, timeout=240)
            check(process.returncode == 0, f"{command} ({service}): exit {process.returncode}")
            reports.append(json.loads(process.stdout))
        checks[command] = compare(*reports)
    return {"release": package, "checks": checks}


def verify_boot(archive):
    report = verify_configured_boot.verify(archive)
    return {"release": report["release"], "input_members": report["input_members"],
            "verified_script_references": report["verified_script_references"],
            "services": {key: {field: value for field, value in row.items() if field != "resource_boot"}
                         for key, row in report["services"].items()}}


def run(archive):
    archive = archive.resolve(strict=True)
    before = archive.stat()
    with archive.open("rb") as file:
        archive_sha = file_digest(file, "sha256").hexdigest()
    with TemporaryDirectory(prefix="basic-resource-acceptance-") as temporary:
        root = Path(temporary)
        release = root / "resources.pyz"
        package = build_release(release, root / "repeat.pyz")
        stages = {
            "world_startup": (verify_boot, (archive,)),
            "resident_scene_queries": (verify_configured_on_demand.verify, (archive, ENTRIES)),
            "world_archive_inventories": (verify_inventories, (archive, release, package)),
            "auxiliary_service_inputs": (verify_service_static_inputs.verify, (archive,)),
            "database_schema": (verify_database_schema.verify, (archive,)),
        }
        completed = {}
        with ThreadPoolExecutor(max_workers=2) as executor:
            submitted = {executor.submit(function, *args): name for name, (function, args) in stages.items()}
            for task in as_completed(submitted):
                name = submitted[task]
                try:
                    detail = task.result()
                    check(detail.get("passed", True) and detail["release"] == package, "different release or failed gate")
                except Exception as exc:
                    completed[name] = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
                else:
                    completed[name] = {"passed": True, **{key: value for key, value in detail.items() if key != "release"}}
                print(f"{name}: {'passed' if completed[name]['passed'] else 'failed'}", file=sys.stderr, flush=True)
    after = archive.stat()
    unchanged = (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
    return {"scope": "offline_basic_resource_acceptance", "passed": unchanged and all(row["passed"] for row in completed.values()),
            "archive": {"size_bytes": before.st_size, "sha256": archive_sha, "stat_unchanged": unchanged},
            "release": package, "stages": {name: completed[name] for name in stages}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    report = run(parser.parse_args().archive)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
