"""Verify archived DNM door data through explicit and detached resident queries."""

import argparse
import hashlib
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tarfile
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, WORLD, build_release, check


REFERENCE = CATALOG.parent / "startup-dnm-door-reference/reference.json"


def read_sitelist(source, witness):
    member_path = witness["relative_path"]
    with tarfile.open(source, "r|gz") as archive:
        for member in archive:
            if member.name != WORLD + member_path:
                continue
            with archive.extractfile(member) as stream:
                raw = stream.read()
            check((len(raw), hashlib.sha256(raw).hexdigest()) == (witness["size_bytes"], witness["sha256"]), member_path)
            return [line.split() for line in raw.decode("ascii").splitlines() if line.strip()]
    raise FileNotFoundError(member_path)


def compare(result, candidate, name_prefix):
    witness = candidate["record"]
    check(result["scene_id"] == candidate["scene_id"] and result["mesh_id"] == "02020", "door source identity")
    check(all(result["source"][key] == candidate["source"][key] for key in ("size_bytes", "sha256")),
          "door source bytes")
    door, = result["doors"]
    check((door["name"], door["label_hex"], door["faces"], door["shared_vertex_indices"], door["pair_state"],
           door["effective_names"]) ==
          (witness["name_ascii"], witness["name_bytes_hex"], witness["endpoint_faces"],
           witness["shared_vertex_indices"], "shared_edge", [name_prefix + witness["name_ascii"]]), "door record")
    for actual, expected in zip(door["slots"], witness["faces"], strict=True):
        slot = expected["reciprocal_slot_zero_based"]
        check(actual == {"face": expected["face"], "slot": slot,
                         "raw_target": expected["neighbor_slots_raw"][slot], "state": "points_to_peer"}, "door slot")


def detached_query(command, archive, explicit):
    argv = [*command, "serve-scenes", "--scene-id", str(explicit["scene_id"])]
    with subprocess.Popen(argv, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        def receive(timeout=20):
            line = lines.get(timeout=timeout)
            check(line is not None, "resident process exited before replying")
            return json.loads(line)

        def request(**fields):
            process.stdin.write(json.dumps(fields) + "\n")
            process.stdin.flush()
            return receive()

        Thread(target=collect, daemon=True).start()
        try:
            startup = receive(timeout=240)
            check(startup["state"] == "ready" and startup["ready_scenes"] == 1, "door scene did not load")
            archive.rename(archive.with_suffix(".detached"))
            check(process.poll() is None and not archive.exists(), "input did not detach")
            result = request(op="mesh-doors", scene_id=explicit["scene_id"], mesh_id="02020")
            check(result["ok"] and result["result"] == explicit, "detached result differs from explicit read")
            check(request(op="shutdown")["ok"] and process.wait(timeout=20) == 0, "resident shutdown")
            return result["result"]
        finally:
            if process.poll() is None:
                process.kill()


def verify(source):
    reference = json.loads(REFERENCE.read_bytes())
    candidate = reference["explicit_scene_candidate"]
    sites = read_sitelist(source, candidate["sitelist"])
    scene = {"scene_id": candidate["scene_id"], "scene_folder": "fb_100ren",
             "dnm_request_order": [row[0] + ".dnm" for row in sites if row[0] != "-1"]}
    [prefix] = [row[1] for row in sites if row[0] == "02020"]
    empty_scene = {"scene_id": 1, "scene_folder": "qy_zhongyuan", "dnm_request_order": ["03060.dnm"]}
    with tempfile.TemporaryDirectory(prefix="resident-dnm-door-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, [scene, empty_scene], None, preload_marks=[458])
        package = build_release(release, root / "second.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name]

        def explicit(scene_id, mesh_id):
            run = subprocess.run([*command, "scene", "--id", str(scene_id), "--mesh-doors", mesh_id],
                                 cwd=root, capture_output=True, timeout=120)
            check(run.returncode == 0, run.stderr.decode("utf-8", errors="replace"))
            return json.loads(run.stdout)

        ordinary = explicit(1, "03060")
        check(ordinary["doors"] == [], "active archive mesh unexpectedly reports doors")
        sample = explicit(458, "02020")
        compare(sample, candidate, prefix)
        detached = detached_query(command, archive, sample)
    return {"scope": "offline_resident_dnm_door", "input_members": count, "release": package,
            "ordinary_active_sample": ordinary, "explicit_scene": sample, "detached_scene": detached}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
