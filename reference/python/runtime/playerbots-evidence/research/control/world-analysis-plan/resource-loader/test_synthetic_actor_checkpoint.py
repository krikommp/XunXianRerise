import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from threading import Thread
from unittest.mock import patch

from synthetic_actor_checkpoint import (
    COMPATIBILITY, FORMAT, VERSION, CheckpointError, SavedActor, SavedPlacement, read_checkpoint, write_checkpoint,
)


class CheckpointTests(unittest.TestCase):
    def test_roundtrips_frozen_logical_snapshots(self):
        reference = Path(__file__).resolve().parent.parent / "synthetic-snapshot-reference" / "matrix.json"
        matrix = json.loads(reference.read_text(encoding="utf-8"))
        logical_a = {row[0]: row for row in matrix["snapshot_a"]}
        replacement = matrix["snapshot_b_replaces_record"]
        logical_b = logical_a | {replacement[0]: replacement}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            for name, logical in (("A", logical_a), ("B", logical_b)):
                records = {
                    identity: SavedActor(identity, generation, "present" if disposition == "live" else "removed",
                                         SavedPlacement(scene_id, tuple(xyz)) if xyz is not None else None)
                    for identity, generation, disposition, scene_id, xyz in logical.values()
                }
                write_checkpoint(path, records)
                decoded = [
                    [row.identity, row.generation, "live" if row.state == "present" else "removed",
                     row.placement.scene_id if row.placement else None,
                     row.placement.xyz if row.placement else None] for row in read_checkpoint(path).values()
                ]
                payload = "".join(json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n"
                                  for row in sorted(decoded))
                self.assertEqual(hashlib.sha256(payload.encode("ascii")).hexdigest(), matrix["logical_sha256"][name])

    def test_rejects_invalid_documents_and_preserves_valid_zero_coordinates(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            valid = {"identity": "A", "generation": 2, "state": "present",
                     "placement": {"scene_id": 80, "xyz": [0, 0, 0]}}
            header = {"format": FORMAT, "compatibility": COMPATIBILITY, "version": VERSION}
            with self.assertRaises(CheckpointError) as captured:
                read_checkpoint(path)
            self.assertEqual(captured.exception.code, "checkpoint_missing")
            for name, invalid in (
                ("version", json.dumps({**header, "version": 2, "actors": [valid]})),
                ("duplicate field", json.dumps({**header, "actors": [valid]}).replace('"version":', '"version": 1, "version":')),
                ("duplicate identity", json.dumps({**header, "actors": [valid, valid]})),
                ("boolean generation", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "generation": True}]})),
                ("zero generation", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "generation": 0}]})),
                ("negative generation", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "generation": -1}]})),
                ("wrong status", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "state": "removed"}]})),
                ("short position", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "placement": {
                    "scene_id": 80, "xyz": [0, 0]}}]})),
                ("NaN", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "placement": {
                    "scene_id": 80, "xyz": [float("nan"), 0, 0]}}]})),
                ("overflow", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "placement": {
                    "scene_id": 80, "xyz": [float("inf"), 0, 0]}}]}).replace("Infinity", "1e309")),
                ("runtime handle", json.dumps({**header, "actors": [valid, {**valid, "identity": "B", "process_id": "old"}]})),
                ("truncated", "{"),
            ):
                with self.subTest(name=name):
                    path.write_text(invalid, encoding="utf-8")
                    with self.assertRaises(CheckpointError) as captured:
                        read_checkpoint(path)
                    self.assertEqual(captured.exception.code, "invalid_checkpoint")
            path.write_bytes(b"\xff")
            with self.assertRaises(CheckpointError) as captured:
                read_checkpoint(path)
            self.assertEqual(captured.exception.code, "invalid_checkpoint")
            with self.assertRaises(CheckpointError):
                write_checkpoint(path, {})
            self.assertEqual(path.read_bytes(), b"\xff")
            path.write_text(json.dumps({**header, "actors": [valid]}), encoding="utf-8")
            self.assertEqual(read_checkpoint(path), {"A": SavedActor("A", 2, "present", SavedPlacement(80, (0, 0, 0)))})

    def test_failed_replacement_preserves_prior_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            old = {"A": SavedActor("A", 1, "present")}
            write_checkpoint(path, old)
            original_bytes = path.read_bytes()
            for target in ("fsync", "replace"):
                with self.subTest(target=target), patch(f"synthetic_actor_checkpoint.os.{target}",
                                                        side_effect=PermissionError("test failure")):
                    with self.assertRaises(CheckpointError) as captured:
                        write_checkpoint(path, {"A": SavedActor("A", 2, "removed")})
                    self.assertEqual(captured.exception.code, "checkpoint_write_failed")
                    self.assertEqual(path.read_bytes(), original_bytes)
                    self.assertEqual(read_checkpoint(path), old)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_exit_before_or_after_atomic_replacement_has_complete_snapshot(self):
        program = """\
import os
import sys
from unittest.mock import patch
from synthetic_actor_checkpoint import SavedActor, write_checkpoint

actual = os.replace
def interrupt(src, dst):
    if sys.argv[2] == "after":
        actual(src, dst)
    os._exit(17)

with patch("synthetic_actor_checkpoint.os.replace", side_effect=interrupt):
    write_checkpoint(sys.argv[1], {"A": SavedActor("A", 2, "removed")})
"""
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "checkpoint.json"
            prior = {"A": SavedActor("A", 1, "present")}
            published = {"A": SavedActor("A", 2, "removed")}
            write_checkpoint(path, prior)
            original_bytes = path.read_bytes()
            for stage, expected in (("before", prior), ("after", published)):
                run = subprocess.run([sys.executable, "-B", "-c", program, str(path), stage],
                                     cwd=Path(__file__).resolve().parent, timeout=15, capture_output=True)
                self.assertEqual(run.returncode, 17, run.stderr.decode("utf-8", "replace"))
                self.assertEqual(read_checkpoint(path), expected)
                self.assertEqual(path.read_bytes() == original_bytes, stage == "before")


@contextmanager
def resident(command, *, startup_timeout=20):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8") as process:
        lines = Queue()

        def collect():
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        Thread(target=collect, daemon=True).start()

        def read(timeout=20):
            line = lines.get(timeout=timeout)
            if line is None:
                raise AssertionError("process ended before a JSON response")
            return json.loads(line)

        def request(op, **fields):
            process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
            process.stdin.flush()
            return read()

        try:
            yield read(startup_timeout), request
            assert request("shutdown")["ok"]
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


class CheckpointProcessTests(unittest.TestCase):
    def test_process_restart_rejects_reused_generation_and_restores_only_explicitly(self):
        from build_resource_app import build
        from test_scene_catalog import HEIGHT
        from test_scene_resources import mesh_fixture
        from test_world_snapshot import fixture

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app, path = root / "app.pyz", root / "checkpoint.json"
            build(app)
            files = fixture()
            files["mb/scenes.txt"] = "header\nfirst\t12\t\t1\nsecond\t13\t\t1\n"
            files["resource/scn/second/mark.xml"] = files["resource/scn/first/mark.xml"]
            terrain = HEIGHT[:4] + struct.pack("<III", 0, 0, 65536) + bytes(65536 * 4) + HEIGHT[16:]
            for name, data in files.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data.encode("gb18030"))
            for name in ("first", "second"):
                directory = root / "resource" / "scn" / name / "area"
                directory.mkdir()
                (directory / "height.float").write_bytes(terrain)
                (directory / "recttree.drt").write_bytes(b"drt" + struct.pack("<QHHHBB", 1 << 63, 0, 0, 4096, 2, 0))
                (directory / "sitelist.txt").write_bytes(b"00001 pos[1,2]\n-1 1\n")
                (directory / "relation.dar").write_bytes(b"dar")
                (directory / "00001.dnm").write_bytes(mesh_fixture(reverse=0))
            base = [sys.executable, "-I", "-S", "-B", str(app), str(root), "serve-scenes",
                    "--synthetic-actors", "--actor-checkpoint", str(path)]
            place = {"scene_id": 12, "alias": "position", "index": 0}

            with resident([*base, "--scene-id", "12"]) as (status, request):
                self.assertEqual(status["checkpoint"]["restored_records"], 0)
                first = request("actor.create", identity="fixture:a")["result"]
                idle = request("actor.create", identity="fixture:idle")["result"]
                removed = request("actor.create", identity="fixture:gone")["result"]
                self.assertTrue(request("actor.remove", handle=removed)["ok"])
                entry = request("actor.enter", handle=first, **place)
                self.assertTrue(entry["ok"], entry)
                saved = request("actor.save")["result"]
                receipt_a = saved["receipt"]
                self.assertEqual(saved["saved_records"], 3)
                self.assertEqual(receipt_a, {"state": "published", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                                             "size_bytes": path.stat().st_size})
                self.assertEqual(request("actor.verify_saved", sha256=receipt_a["sha256"])["result"],
                                 {**receipt_a, "state": "confirmed", "records": 3})
                self.assertEqual(request("actor.members", scene_id=12)["result"]["members"], [first])
                self.assertIsNone(request("actor.get", handle=idle)["result"]["placement"])
                self.assertTrue(request("actor.remove", handle=first)["ok"])
                unsaved = request("actor.create", identity="fixture:a")["result"]
                self.assertEqual(unsaved["generation"], 2)
                self.assertEqual(request("actor.verify_saved", sha256=receipt_a["sha256"])["result"]["state"], "confirmed")
                self.assertIsNone(request("actor.get", handle=unsaved)["result"]["placement"])
            self.assertEqual(read_checkpoint(path), {
                "fixture:a": SavedActor("fixture:a", 1, "present", SavedPlacement(12, (1, 2, 3))),
                "fixture:idle": SavedActor("fixture:idle", 1, "present"),
                "fixture:gone": SavedActor("fixture:gone", 1, "removed"),
            })

            with resident([*base, "--scene-id", "13", "--restore-actors"]) as (status, request):
                self.assertEqual(status["checkpoint"]["restored_records"], 3)
                self.assertEqual(status["checkpoint"]["restored_receipt"],
                                 {key: receipt_a[key] for key in ("sha256", "size_bytes")})
                actor = request("actor.saved", identity="fixture:a")["result"]
                self.assertEqual(actor["placement"], {"scene_id": 12, "xyz": [1, 2, 3]})
                self.assertEqual(request("actor.activate", identity="fixture:gone")["error"], "saved_actor_unavailable")
                second = request("actor.activate", identity="fixture:a")["result"]
                self.assertEqual(second["generation"], unsaved["generation"])
                self.assertNotEqual(second["process_id"], unsaved["process_id"])
                self.assertEqual(request("actor.enter", handle=unsaved, scene_id=False)["error"], "stale_process")
                self.assertEqual(request("actor.place_saved", handle=second)["error"], "scene_not_ready")
                self.assertIsNone(request("actor.get", handle=second)["result"]["placement"])
                self.assertEqual(request("actor.members", scene_id=13)["result"]["members"], [])

            with resident([*base, "--scene-id", "12", "--restore-actors"]) as (status, request):
                self.assertEqual(request("actor.members", scene_id=12)["result"]["members"], [])
                self.assertEqual(request("actor.create", identity="fixture:a")["error"], "saved_actor_pending")
                third = request("actor.activate", identity="fixture:a")["result"]
                self.assertEqual(third["generation"], second["generation"])
                self.assertNotEqual(third["process_id"], second["process_id"])
                self.assertTrue(request("actor.place_saved", handle=third)["ok"])
                for obsolete in (first, unsaved, second):
                    for op in ("actor.get", "actor.enter", "actor.remove"):
                        self.assertEqual(request(op, handle=obsolete)["error"], "stale_process")
                self.assertEqual(request("actor.members", scene_id=12)["result"]["members"], [third])
                self.assertEqual(request("actor.get", handle=third)["result"]["placement"]["xyz"], [1, 2, 3])
                receipt_b = request("actor.save")["result"]["receipt"]
                self.assertNotEqual(receipt_b["sha256"], receipt_a["sha256"])
                self.assertEqual(request("actor.verify_saved", sha256=receipt_a["sha256"])["error"], "checkpoint_changed")
                self.assertEqual(request("actor.verify_saved", sha256="bad")["error"], "invalid_checkpoint_receipt")
                published = path.read_bytes()
                path.write_bytes(b"{")
                self.assertEqual(request("actor.verify_saved", sha256=receipt_b["sha256"])["error"], "invalid_checkpoint")
                path.unlink()
                self.assertEqual(request("actor.verify_saved", sha256=receipt_b["sha256"])["error"], "checkpoint_missing")
                path.write_bytes(published)
                self.assertEqual(request("actor.verify_saved", sha256=receipt_b["sha256"])["result"]["state"], "confirmed")
                self.assertEqual(request("actor.members", scene_id=12)["result"]["members"], [third])
                self.assertEqual(request("actor.get", handle=third)["result"]["placement"]["xyz"], [1, 2, 3])
            self.assertEqual(read_checkpoint(path)["fixture:a"].generation, 2)

            corrupted = root / "corrupt.json"
            corrupted.write_text("{", encoding="utf-8")
            run = subprocess.run([*base[:-1], str(corrupted), "--scene-id", "12", "--restore-actors"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=20)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(json.loads(run.stdout)["error"], "invalid_checkpoint")
            self.assertEqual(read_checkpoint(path)["fixture:a"].generation, 2)
