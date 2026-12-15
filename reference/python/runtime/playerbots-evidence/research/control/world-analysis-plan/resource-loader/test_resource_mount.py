"""Mount semantics with original-format, synthetic DPK and tar fixtures."""

import io
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path

from resource_mount import WORLD, WorldResources
from dpk_lib import BLOCK, encode_whsc_uncompressed


def make_pack(files):
    names, entries = bytearray(), bytearray()
    for block, name in enumerate(files, 3):
        entries.extend(struct.pack("<BII", 1, len(names), block))
        names.extend(name.encode("ascii") + b"\0")
    chunks = [entries, names, *files.values()]
    raw = bytearray((len(chunks) + 1) * BLOCK)
    raw[:12] = b"whpackage1.0"
    struct.pack_into("<I", raw, 28, len(chunks) + 1)
    for block, chunk in enumerate(chunks, 1):
        stream = encode_whsc_uncompressed(chunk)
        if len(stream) > BLOCK - 32:
            raise ValueError("fixture requires a single-block WHSC member")
        offset = block * BLOCK
        struct.pack_into("<4I", raw, offset, 0, 0, block, len(stream))
        raw[offset + 32:offset + 32 + len(stream)] = stream
    return bytes(raw)


def make_tar(path, files):
    with tarfile.open(path, "w:gz") as arc:
        for name, data in files:
            info = tarfile.TarInfo(WORLD + name)
            info.size = len(data)
            arc.addfile(info, io.BytesIO(data))


class TestWorldResources(unittest.TestCase):
    def test_directory_and_archive_agree(self):
        loose = b"x" * 4500
        files = {
            "mb.dpk": make_pack({"common.txt": b"original", "only-pack.txt": b"from pack"}),
            "script.dpk": make_pack({"common.txt": b"script"}),
            "mb/common.txt": b"loose override",
            "dynamicmb/common.txt": b"live dynamic",
            "dynamicmb/mb.dpk": make_pack({"separate.txt": b"nested", "common.txt": b"archival"}),
            "resource/scn/map/area/file.bin": loose,
        }
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            world = folder / "TTYGZS"
            for name, blob in files.items():
                path = world / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(blob)
            archive = folder / "archive.tar.gz"
            make_tar(archive, files.items())
            for source in (world, archive):
                with self.subTest(source=source.name), WorldResources(source) as mounted:
                    self.assertEqual(mounted.names("mb"), ("common.txt", "only-pack.txt"))
                    self.assertEqual(mounted.read("mb", "common.txt").data, b"loose override")
                    self.assertEqual(mounted.read("mb", "common.txt").source, "disk")
                    hidden = mounted.read_packed("mb", "common.txt")
                    self.assertEqual((hidden.data, hidden.source, hidden.origin),
                                     (b"original", "pack", "mb.dpk!/common.txt"))
                    member = mounted.read("mb", "only-pack.txt")
                    self.assertEqual((member.data, member.source, member.root_block),
                                     (b"from pack", "pack", 4))
                    self.assertEqual(member.origin, "mb.dpk!/only-pack.txt")
                    self.assertEqual(mounted.read("script", "common.txt").data, b"script")
                    with self.assertRaises(FileNotFoundError):
                        mounted.read("mb", "COMMON.txt")
                    with self.assertRaises(FileNotFoundError):
                        mounted.read("dynamicmb", "COMMON.txt")
                    self.assertEqual(mounted.read("dynamicmb", "common.txt").data, b"live dynamic")
                    self.assertEqual(mounted.names("dynamicmb"), ("common.txt",))
                    with self.assertRaises(FileNotFoundError):
                        mounted.read("dynamicmb", "separate.txt")
                    with self.assertRaises(FileNotFoundError):
                        mounted.read("dynamicmb", "mb.dpk")
                    self.assertEqual(mounted.read("dynamicpack", "separate.txt").data, b"nested")
                    self.assertEqual(mounted.read("scn", "map\\area\\file.bin").data, loose)
                    with self.assertRaises(ValueError):
                        mounted.read("mb", "../script/common.txt")
                with self.assertRaises(RuntimeError):
                    mounted.read("mb", "common.txt")

    def test_duplicate_member_and_restricted_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            arc = Path(tmp) / "test.tar.gz"
            files = [("script/a.c", b"a"), ("script/a.c", b"b"), ("mb/x", b"x")]
            make_tar(arc, files)
            with self.assertRaisesRegex(ValueError, "duplicate loose resource"):
                with WorldResources(arc):
                    pass
            with WorldResources(arc, "mb") as subset:
                self.assertEqual(subset.names("mb"), ("x",))
                with self.assertRaises(KeyError):
                    subset.names("script")
            make_tar(arc, [("mb/../outside", b"unexpected")])
            with self.assertRaisesRegex(ValueError, "invalid mount-relative"):
                with WorldResources(arc):
                    pass
            with self.assertRaisesRegex(ValueError, "directory has no world resource"):
                with WorldResources(Path(tmp)):
                    pass
            make_tar(arc, [])
            with self.assertRaisesRegex(ValueError, "archive has no files"):
                with WorldResources(arc):
                    pass


if __name__ == "__main__":
    unittest.main()
