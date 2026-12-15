"""Build an isolated practice client with its loose skill icons in the GUI catalogue."""

import argparse
import mmap
from pathlib import Path
import shutil
import struct
import sys
from xml.etree import ElementTree
from contextlib import contextmanager

PLAN = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PLAN.parents[3]), str(PLAN / "batch1-table-reader")]
from dpk_lib import BLOCK, Dpk, encode_whsc_uncompressed
from read_table import directory


@contextmanager
def catalogue(path):
    with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if data[:12].rstrip(b"\0") != b"whpackage1.0":
            raise ValueError("unsupported resource archive")
        pack = Dpk.__new__(Dpk)
        pack.path, pack.bytes = path, data
        pack.block_count = struct.unpack_from("<I", data, 28)[0]
        yield pack, directory(pack)


def insert_offset(index, names, folder):
    stack = []
    pos = 0
    while pos < len(index):
        tag = index[pos]
        if tag == 3:
            if stack == folder.encode("ascii").split(b"/"):
                return pos
            stack.pop()
            pos += 1
        elif tag == 2:
            offset, = struct.unpack_from("<I", index, pos + 1)
            stack.append(names[offset:names.index(b"\0", offset)].lower())
            pos += 5
        else:
            pos += 9
    raise ValueError(f"missing directory {folder}")


def write_member(stream, payload, root=None):
    data = encode_whsc_uncompressed(payload)
    first = stream.seek(0, 2) // BLOCK
    if root is None:
        root = first
        first += 1
    block = bytearray(BLOCK)
    if root == first:
        struct.pack_into("<I", block, 16, 1484687668)
    if root < first:
        stream.seek(root * BLOCK)
        block[:32] = stream.read(32)
    extra = max(0, (len(data) - (BLOCK - 32) + BLOCK - 9) // (BLOCK - 8))
    struct.pack_into("<IIII", block, 0, 0, first if extra else 0, first + extra - 1 if extra else root, len(data))
    block[32:32 + min(BLOCK - 32, len(data))] = data[:BLOCK - 32]
    stream.seek(root * BLOCK)
    stream.write(block)
    stream.seek(first * BLOCK)
    previous = root
    for i in range(extra):
        offset = BLOCK - 32 + i * (BLOCK - 8)
        stream.write(struct.pack("<II", previous, first + i + 1 if i + 1 < extra else 0))
        stream.write(data[offset:offset + BLOCK - 8].ljust(BLOCK - 8, b"\0"))
        previous = first + i
    return root


def ordered_icons(config):
    # tty_gui.dll uses a binary search for a name in the icon suit.
    root = ElementTree.fromstring(config)
    root[:] = sorted(root, key=lambda entry: entry.attrib["name"].lower())
    ElementTree.indent(root)
    xml = ElementTree.tostring(root, encoding="utf-8").replace(b"\n", b"\r\n")
    return config[:config.index(b"<config>")] + xml


def build(source, output, effects):
    source, output = source.resolve(), output.resolve()
    if output.exists() or source in output.parents or not (source / "release/tty3d.exe").is_file():
        raise ValueError("expected an existing client and a separate new destination")
    folder = source / "resource/gui/icon/skill"
    config_path = "gui/icon/skill/config.xml"
    with catalogue(source / "resource.dpk") as (pack, existing):
        index, names = pack.extract(1), bytearray(pack.extract(2))
        config = pack.extract(existing[config_path])
        icons = {"gui/icon/skill/" + p.name.lower(): p.read_bytes() for p in sorted(folder.glob("*.png"))
                 if "gui/icon/skill/" + p.name.lower() not in existing}
        if not icons or any(not data.startswith(b"\x89PNG\r\n\x1a\n") for data in icons.values()):
            raise ValueError("no missing icons or invalid PNG")
    # The UI resolves <skill/name> through this XML before opening any PNG.
    registered = {node.attrib["name"].lower() for node in ElementTree.fromstring(config)}
    lines = []
    for path, payload in icons.items():
        name = Path(path).stem
        if not name.isascii() or not name.isalnum() or name in registered:
            raise ValueError(f"invalid or duplicate skill icon name {name}")
        if struct.unpack_from(">II", payload, 16) != (64, 64):
            raise ValueError(f"unexpected icon dimensions {name}")
        lines.append(f'  <icon size="64,64" name="{name}" file="{name}.png" />\r\n'.encode("ascii"))
    config = ordered_icons(config.replace(b"</config>", b"".join(lines) + b"</config>"))
    if len(ElementTree.fromstring(config)) != len(registered) + len(icons):
        raise ValueError("unexpected skill icon registration count")
    # Client method units 3465, 3467 and 10299. The older build has the
    # dependent textures but lacks these three resources and the mgx directory.
    additions = dict(icons)
    with catalogue(effects / "resource.dpk") as (pack, entries):
        for path in ("gfx/gfx/jn_fyujian_001.gfx", "gfx/gfx/jn_fyujian_003.gfx", "gfx/mgx/jn_yjianguang_001.mgx"):
            if path not in existing:
                additions[path] = pack.extract(entries[path])
    shutil.copytree(source, output, ignore=lambda p, files: {"log"} if Path(p) == source else set())
    (output / "resource" / config_path).write_bytes(config)
    archive = output / "resource.dpk"
    with archive.open("r+b") as stream:
        def label(name):
            offset = len(names)
            names.extend(name.encode("gb18030") + b"\0")
            return offset

        for folder in sorted({p.rsplit("/", 1)[0] for p in additions}):
            create = folder == "gfx/mgx" and not any(p.startswith(folder + "/") for p in existing)
            pos = insert_offset(index, names, "gfx" if create else folder)
            entries = bytearray(struct.pack("<BI", 2, label("mgx")) if create else b"")
            for path, data in additions.items():
                parent, name = path.rsplit("/", 1)
                if parent == folder:
                    entries.extend(struct.pack("<BII", 1, label(name), write_member(stream, data)))
            if create:
                entries.append(3)
            index = index[:pos] + entries + index[pos:]
        write_member(stream, index, 1)
        write_member(stream, names, 2)
        write_member(stream, config, existing[config_path])
        count = stream.seek(0, 2) // BLOCK
        stream.seek(28)
        stream.write(struct.pack("<I", count))
    with catalogue(archive) as (pack, updated):
        if len(updated) != len(existing) + len(additions) or not existing.items() <= updated.items():
            raise ValueError("original resource catalogue changed")
        if pack.extract(updated[config_path]) != config:
            raise ValueError("skill icon registration mismatch")
        for path, data in additions.items():
            if pack.extract(updated[path]) != data:
                raise ValueError(f"resource mismatch: {path}")
        print("verified", len(existing), "existing entries and", len(icons), "new skill icons")
        print("skill effects", [k for k in updated if any(s in k for s in ("jn_fyujian", "jn_xelai_002",
                                                                           "jn_yjianguang_001"))])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("effects", type=Path)
    args = parser.parse_args()
    build(args.source, args.output, args.effects)
