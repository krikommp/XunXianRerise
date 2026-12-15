"""Verify combined resource boot for both configured services from data-only inputs."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE, SCRIPTS_REFERENCE, _compare_scripts, compare
from verify_configured_scenes import ENTRIES, PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import INTERLOCUTION_YEAR, ISOLATED_PYTHON, build_release, check, verify_common_startup


def verify(original):
    reference = json.loads(REFERENCE.read_bytes())
    preload = json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
    nav_by_id = {row["scene_id"]: row for row in preload}
    scripts = json.loads((SCRIPTS_REFERENCE / "reference.json").read_bytes())
    services, requests = {}, []
    with tempfile.TemporaryDirectory(prefix="configured-resource-boot-") as temporary:
        root = Path(temporary)
        fixture, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, config_hashes, members = make_configured_archive(original, fixture, preload, None, preload_marks=nav_by_id)
        check(not any(Path(path).suffix in {".so", ".exe", ".dll"} for path in members),
              "data fixture contains executable members")
        package = build_release(release, root / "second.pyz")
        for service in ENTRIES:
            command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, fixture.name, "boot", "--from-config",
                       "--service", service, "--configured-preload", "--interlocution-year", str(INTERLOCUTION_YEAR)]
            run = subprocess.run(command, cwd=root, capture_output=True, timeout=240)
            result = json.loads(run.stdout) if run.stdout else {}
            check(run.returncode == 0,
                  f"{service}: {result.get('configured_preload', {}).get('status')}: "
                  + run.stderr.decode(errors="replace"))
            verify_common_startup(result)
            route = result["configured_preload"]
            scene_check = compare({**route, "configuration": result["configuration"]},
                                  reference, nav_by_id, members, service, config_hashes)
            rows = _compare_scripts(route["script_requests"], service, scripts)
            requests.extend(rows)
            services[service] = {"verified_script_references": len(rows),
                                 "selected_ids": scene_check["selected_ids"],
                                 "skipped_ids": scene_check["skipped_ids"],
                                 "dnm_requests": scene_check["dnm_requests"],
                                 "resource_boot": result}
    expected = (SCRIPTS_REFERENCE / "ordered-references.jsonl").read_bytes()
    joined = "".join(json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n" for row in requests)
    observed = joined.encode("ascii")
    check(observed == expected and hashlib.sha256(observed).hexdigest() == scripts["ordered_projection"]["sha256"],
          "ordered scene and area startup references")
    return {"scope": "offline_configured_resource_boot", "input_members": count, "release": package,
            "services": services, "verified_script_references": len(requests)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
