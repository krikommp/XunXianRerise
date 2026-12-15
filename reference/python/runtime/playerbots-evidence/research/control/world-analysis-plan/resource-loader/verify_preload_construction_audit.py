"""Audit offline first-refresh construction across all 27 configured preload scenes."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_scenes import ENTRIES, PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check


def verify(source):
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    routes = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]
    with tempfile.TemporaryDirectory(prefix="preload-construction-audit-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None,
                                               preload_marks=[row["scene_id"] for row in preload])
        package = build_release(release, root / "repeat.pyz")
        services = {}
        for service in ENTRIES:
            command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name,
                       "preload-construction-audit", "--service", service, "--seed", "0"]
            process = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=480)
            check(process.returncode == 0, f"{service}: preload-construction-audit failed: {process.stderr}")
            report = json.loads(process.stdout)
            expected_ids = routes[service]["scene_ids_in_table_order"]
            check([item["scene_id"] for item in report["scenes"]] == expected_ids,
                  f"{service}: constructed scene order differs from preload baseline")
            check(report["scene_count"] == len(expected_ids) and report["total_registered_objects"] > 0,
                  f"{service}: unexpected preload construction counts")
            services[service] = report
    return {
        "scope": "offline_preload_construction_audit",
        "passed": True,
        "input_members": count,
        "release": package,
        "services": services,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=False, indent=2))
