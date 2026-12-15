"""Verify archived polygon lookups and DNM face bindings through the packaged reader."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


REFERENCE = CATALOG.parent / "mark-region-coverage/archive-mark-index.jsonl"


def verify(archive):
    cases = [(177, 608, 0, 577), (177, 649.5, 0, 575.5), (458, 816.28205, 0, 635.42315)]
    requests = [{"op": "mark-region-at", "scene_id": scene_id, "x": x, "y": y, "z": z}
                for scene_id, x, y, z in cases]
    requests.extend({"op": "mesh-logic", "scene_id": 458, "mesh_id": "02020", "face_index": face}
                    for face in (31, 32, 33))
    requests.append({"op": "shutdown"})
    folders = {"177": "fb_vip", "458": "fb_100ren"}
    with TemporaryDirectory(prefix="mark-region-query-") as path:
        root = Path(path)
        fixture, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(archive, fixture, (), None, extra_scene_folders=folders.values())
        release_info = build_release(release, root / "repeat.pyz")
        command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, fixture.name, "serve-scenes",
                   "--from-config", "--scene-id", "177", "--scene-id", "458"]
        process = subprocess.run(command, cwd=root, input="".join(json.dumps(row) + "\n" for row in requests),
                                 capture_output=True, encoding="utf-8", check=True, timeout=240)
    startup, single, outside, overlapping, *replies = map(json.loads, process.stdout.splitlines())
    check(startup["ready_scenes"] == 2 and all(reply["ok"] for reply in (single, outside, overlapping, *replies)),
          "both scene resources must be ready and all queries must complete")
    with REFERENCE.open(encoding="utf-8") as stream:
        sources = {row["folder"]: row for raw in stream if (row := json.loads(raw))["folder"] in folders.values()}
    single, outside, overlapping = [reply["result"] for reply in (single, outside, overlapping)]
    for row in (single, outside, overlapping):
        original = sources[folders[str(row["scene_id"])]]
        source, = row["sources"]
        check(all(source[field] == original[field] for field in ("origin", "size_bytes", "sha256")), "mark byte identity")
    check(single["cell"] == [38, 36] and single["winner"]["area_id"] == 2601
          and single["winner"]["decision"] == "single_record_type_match"
          and "intersections" not in single["winner"], "singleton cell beyond polygon")
    check(outside["state"] == "outside_atlas" and outside["winner"] is None, "outside atlas after rounding")
    check(overlapping["winner"]["area_id"] == 3278
          and overlapping["winner"]["decision"] == "selected_by_smaller_extent", "overlap tie on secondary parameter")
    relevant = {row["area_id"]: row["decision"] for row in overlapping["candidates"] if row["area_id"] is not None}
    check(relevant[3265] == "first_polygon_match" and relevant[3274] == "outside_polygon", "overlap candidate trace")
    empty, first, second, shutdown = [reply["result"] for reply in replies]
    check(shutdown == {"state": "stopped"} and empty["face_index"] == 31
          and empty["active_record"] is None and not empty["records"], "unbound DNM face")
    for record, face, index, offset in ((first, 32, 0, 2907), (second, 33, 1, 2927)):
        check(record["face_index"] == face and record["active_record"] ==
              {"record_index": index, "offset": offset, "first_hex": "5f647a635f6d656e", "second_hex": ""}
              and record["records"] == [record["active_record"]] and not record["invalid_bindings"]
              and record["source"]["sha256"] == "8587930592e68276bea2c27247af9c95c36f33084caf4c9a4cc4f62f787f1298",
              f"DNM logic record for face {face}")
    return {"passed": True, "input_members": count, "release": release_info,
            "single": single, "outside": outside, "overlap": overlapping, "mesh_logic": [empty, first, second]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), indent=2))
