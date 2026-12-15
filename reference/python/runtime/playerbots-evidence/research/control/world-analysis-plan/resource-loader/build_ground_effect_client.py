"""Build a separate practice client for checking ground-placed method effects."""

import argparse
from pathlib import Path
import shutil
import struct

from build_practice_icons import BLOCK, Dpk, write_member


def method_catalogue(path):
    # This client shares name suffixes in its string pool (offsets can be mid-string).
    pack = Dpk(path)
    raw, names = pack.extract(1), pack.extract(2)
    pos, parents, entries = 0, [], {}
    while pos < len(raw):
        kind = raw[pos]
        pos += 1
        if kind == 3:
            if parents:
                parents.pop()
            continue
        offset, = struct.unpack_from("<I", raw, pos)
        pos += 4
        name = names[offset:names.index(b"\0", offset)].decode("gb18030").lower()
        if kind == 2:
            parents.append(name)
            continue
        if kind != 1:
            raise ValueError("invalid client directory")
        block, = struct.unpack_from("<I", raw, pos)
        pos += 4
        member = "/".join([*parents, name])
        if member in entries or not 2 < block < pack.block_count:
            raise ValueError(f"invalid client member {member}")
        entries[member] = block
    return pack, entries


# Limit the experiment to the three reported skills, including their mirror/luck branches.
# 3020 renders via client trigger 30010, independently of server hit simulation.
GROUND_UNITS = {"yx": {1790}, "fs": {503, 505, 6693}}


def ground_effects(payload, units):
    changed = {}
    lines = payload.splitlines(keepends=True)
    for i, line in enumerate(lines):
        cells = line.split(b"\t")
        if (len(cells) < 9 or cells[1:3] != [b"0", b"10002"] or cells[7] != b"4"
                or not cells[4].isdigit() or int(cells[4]) not in units):
            continue
        trigger = int(cells[0])
        if trigger == 400614:  # 4045 shares the unit and uses its own trigger.
            continue
        if trigger in changed:
            raise ValueError(f"duplicate client trigger {trigger}")
        changed[trigger] = int(cells[4])
        cells[2] = b"30010"
        lines[i] = b"\t".join(cells)
    if set(changed.values()) != units:
        raise ValueError(f"incomplete ground effects {changed}")
    return b"".join(lines), changed


def build(source, output):
    source, output = source.resolve(), output.resolve()
    if output.exists() or source in output.parents or not (source / "release/tty3d.exe").is_file():
        raise ValueError("expected an existing client and a separate new destination")
    updates = {}
    pack, entries = method_catalogue(source / "mb.dpk")
    for career, units in GROUND_UNITS.items():
        path = f"skill/trigger_{career}.txt"
        data, changes = ground_effects(pack.extract(entries[path]), units)
        updates[path] = data
        print(path, changes, flush=True)
    shutil.copytree(source, output, ignore=lambda p, files: {"log"} if Path(p) == source else set())
    archive = output / "mb.dpk"
    with archive.open("r+b") as stream:
        for path, data in updates.items():
            write_member(stream, data, entries[path])
        count = stream.seek(0, 2) // BLOCK
        stream.seek(28)
        stream.write(struct.pack("<I", count))
    pack, updated = method_catalogue(archive)
    if entries != updated or any(pack.extract(updated[path]) != data for path, data in updates.items()):
        raise ValueError("ground effect archive mismatch")
    print("Verified", len(entries), "entries and", len(updates), "updated client tables")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.source, args.output)
