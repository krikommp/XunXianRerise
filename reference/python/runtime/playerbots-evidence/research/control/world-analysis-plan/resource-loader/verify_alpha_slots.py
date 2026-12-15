"""Verify terrain alpha slot offsets and scene descriptors on the recovery archive."""

import argparse
import re
import tarfile
import unittest
from collections import Counter
from pathlib import PurePosixPath

from scene_resources import load_scene_resource, terrain_alpha_slots


def members(archive, pattern):
    with tarfile.open(archive, "r|gz") as stream:
        for entry in stream:
            _, marker, path = entry.name.partition("/TTYGZS/resource/scn/")
            if marker and entry.isfile() and re.fullmatch(pattern, path):
                yield PurePosixPath(path), stream.extractfile(entry).read()


def verify(archive):
    check = unittest.TestCase()
    descriptors = {path.parts[0]: load_scene_resource(str(path), raw)
                   for path, raw in members(archive, r"[^/]+/layer\.xml")}
    check.assertEqual(len(descriptors), 242)
    counts = Counter()
    for path, raw in members(archive, r"[^/]+/[^/]+/bits_alpha\.byte"):
        counts["tiles"] += 1
        alpha = load_scene_resource(str(path), raw)
        root = descriptors[path.parts[0]]
        slots = tuple(terrain_alpha_slots(alpha, root))
        check.assertEqual(b"".join(item["samples"] for item in slots), raw[4:], str(path))
        for item in slots:
            index = item["index"]
            reference = root.find(f"./Layers/Layer[Index='{index}']")
            check.assertIsNotNone(reference, str(path))
            alias = reference.findtext("Alias", "")
            check.assertEqual(item["descriptor"]["Alias"], alias, str(path))
            counts["slots"] += 1
            counts["empty_alias"] += not alias
        if str(path) == "fb_100ren/(2,2)/bits_alpha.byte":
            check.assertEqual(slots[6]["index"], 7)
            check.assertEqual(slots[6]["descriptor"]["Alias"], "lc_dimian08")
    check.assertEqual(counts, {"tiles": 1443, "slots": 9694, "empty_alias": 639})
    print(dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    verify(parser.parse_args().archive)
