"""Exercise timestamp checks and safe table replacement with archived input bytes."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, INCLUDES, PAYLOAD
from verify_resource_app import CATALOG, ISOLATED_PYTHON, build_release, check


REFERENCE = CATALOG.parent / "world-event-reference/reference.json"
TIME_REFERENCE = REFERENCE.parent / "mtime-fixture/reference.json"


def isolate(source, output, reference):
    index, table = (reference[key] for key in ("active_dynamic_index", "active_table"))
    expected = {entry["archive_member"]: entry for entry in (index, table)}
    required = {PAYLOAD + path for path in (*ENTRIES.values(), *INCLUDES)} | expected.keys()
    inputs = {}
    with tarfile.open(source, "r|gz") as original, tarfile.open(output, "w:gz", compresslevel=1) as isolated:
        for member in original:
            if member.name not in required:
                continue
            check(member.isfile() and member.name not in inputs, member.name)
            with original.extractfile(member) as stream:
                raw = stream.read()
            if witness := expected.get(member.name):
                check((len(raw), hashlib.sha256(raw).hexdigest()) == (witness["size_bytes"], witness["sha256"]), member.name)
            record = tarfile.TarInfo(member.name)
            record.size, record.mtime = len(raw), int(member.mtime)
            isolated.addfile(record, io.BytesIO(raw))
            inputs[member.name] = (raw, record.mtime)
    check(inputs.keys() == required, "isolated reload inputs")
    return inputs[table["archive_member"]]


def write_candidates(root, raw, stamp):
    records = raw.splitlines(keepends=True)
    fields = records[1].split(b"\t")
    event, original = int(fields[1]), fields[2]
    check(original in (b"0", b"1"), "first event switch")
    changed = b"0" if original == b"1" else b"1"
    fields[2] = changed
    records[1] = b"\t".join(fields)
    modified = b"".join(records)
    valid_a, invalid, valid_b = stamp + 1, stamp - 1, stamp - 2
    cases = (("same.txt", modified, stamp), ("changed.txt", modified, valid_a),
             ("missing.txt", None, None), ("invalid.txt", b"\xff", invalid),
             ("same-after-invalid.txt", raw, invalid), ("retry.txt", raw, valid_b),
             ("repeat.txt", modified, valid_b), ("zero.txt", modified, 0))
    for name, content, mtime in cases:
        if content is not None:
            path = root / name
            path.write_bytes(content)
            os.utime(path, ns=(mtime * 1_000_000_000, mtime * 1_000_000_000))
    subsecond = root / "same-second.txt"
    subsecond.write_bytes(modified)
    clock = stamp * 1_000_000_000 + 250_000_000
    os.utime(subsecond, ns=(clock, clock))
    check(subsecond.stat().st_mtime_ns == clock, "subsecond mutation was not stored")
    names = [name for name, _, _ in cases]
    names.insert(1, subsecond.name)
    return names, event, original.decode("ascii"), changed.decode("ascii"), modified


def verify(source):
    reference = json.loads(REFERENCE.read_bytes())
    table = reference["active_table"]
    mtime_fixture = json.loads(TIME_REFERENCE.read_bytes())["independent_fixture_matrix"]
    with tempfile.TemporaryDirectory(prefix="offline-world-event-reload-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        raw, stamp = isolate(source, archive, reference)
        candidates, event, initial, changed, modified = write_candidates(root, raw, stamp)
        check((stamp, initial) == (mtime_fixture["baseline_token_seconds"], mtime_fixture["baseline_key_5_column_2_raw"]),
              "independent archived timestamp and sample switch")
        package = build_release(release, root / "second.pyz")
        arguments = [argument for name in candidates for argument in ("--candidate", name)]
        reports = {}
        for service, entry in ENTRIES.items():
            command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "world-event-reload",
                       "--from-config", "--service", service, "--event-id", str(event), *arguments]
            run = subprocess.run(command, cwd=root, capture_output=True, timeout=120)
            check(run.returncode == 0, run.stderr.decode("utf-8", errors="replace"))
            report = json.loads(run.stdout)
            baseline = report["baseline"]
            check(report["configuration"] == entry and baseline["mtime_seconds"] == stamp
                  and baseline["records"] == baseline["indexed_keys"] == table["data_records"]
                  and baseline["member"]["sha256"] == table["sha256"]
                  and baseline["events"] == [{"event_id": event, "line": 2, "enabled_raw": initial}],
                  f"{service}: baseline")
            states = [checkup["state"] for checkup in report["checks"]]
            check(states == ["unchanged", "unchanged", "replaced", "missing", "rejected", "unchanged", "replaced", "unchanged",
                             "invalid_mtime"], service)
            snapshots = [checkup["active"] for checkup in report["checks"]]
            changes = [row["events"][0]["enabled_raw"] for row in snapshots]
            check(changes == [initial, initial, changed, changed, changed, changed, initial, initial, initial],
                  f"{service}: active table")
            check([row["mtime_seconds"] for row in snapshots] == [stamp, stamp, stamp + 1, stamp + 1, stamp + 1,
                                                                  stamp + 1, stamp - 2, stamp - 2, stamp - 2],
                  f"{service}: accepted timestamp")
            check([row["observed_mtime_seconds"] for row in report["checks"]] ==
                  [stamp, stamp, stamp + 1, stamp + 1, stamp - 1, stamp - 1, stamp - 2, stamp - 2, stamp - 2],
                  f"{service}: observed timestamp")
            check([row["reload_requested"] for row in report["checks"]] ==
                  [False, False, True, False, True, False, True, False, False], f"{service}: reload decision")
            check(report["checks"][4]["reason"] == "text_decode", f"{service}: failed candidate")
            check(snapshots[2]["member"]["sha256"] == hashlib.sha256(modified).hexdigest()
                  and snapshots[6]["member"]["sha256"] == table["sha256"], f"{service}: published source")
            reports[service] = report
    return {"scope": "offline_world_event_reload_acceptance", "release": package, "services": reports}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
