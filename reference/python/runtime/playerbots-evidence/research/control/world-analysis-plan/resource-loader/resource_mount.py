"""Read files from a world snapshot using the archive's separate resource roots."""

import hashlib
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import zlib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path


HERE = Path(__file__).resolve().parent
FOLDERS = [(HERE.parent / "batch1-table-reader", "read_table.py")]
if len(HERE.parents) > 4:
    FOLDERS.append((HERE.parents[4], "dpk_lib.py"))
for folder, module in FOLDERS:
    if Path(__file__).is_file() and (folder / module).is_file() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from dpk_lib import Dpk
from read_table import directory, resource_path


WORLD = "home/xxserver-snapshot/payload/runtime/xx/shm/TTYGZS/"
LOOSE = {"mb": "mb", "dynamicmb": "dynamicmb", "script": "script", "scn": "resource/scn"}
PACKS = {"mb": "mb.dpk", "script": "script.dpk", "dynamicpack": "dynamicmb/mb.dpk"}
NAMESPACES = tuple(dict.fromkeys((*LOOSE, *PACKS)))


@dataclass(frozen=True)
class MountedResource:
    namespace: str
    path: str
    data: bytes
    source: str             # "disk" for a loose member (also inside a tar), or "pack"
    origin: str             # World-root-relative path, with !/ before a packed member
    root_block: int | None = None
    mtime_seconds: int | None = None


def describe_member(member):
    return {"source": member.source, "origin": str(member.origin), "size_bytes": len(member.data),
            "sha256": hashlib.sha256(member.data).hexdigest()}


class WorldResources:
    """Read an archived tar.gz or an unpacked TTYGZS root. Use as a context manager.

    Names are case-sensitive, sorted and relative to their namespace, including
    when Windows would normally accept another spelling. Links are skipped. A
    context indexes a stable input tree. Reopen after changing its file names.
    dynamicpack is explicitly selectable; its placement alone does not prove
    the world uses it as a fallback for the loose dynamicmb namespace.
    """

    def __init__(self, archive, namespaces=None, *, archive_prefix=WORLD):
        self.root = Path(archive).resolve()
        self.archive_prefix = resource_path(archive_prefix.rstrip("/")) + "/"
        if isinstance(namespaces, str):
            namespaces = (namespaces,)
        self.namespaces = tuple(dict.fromkeys(NAMESPACES if namespaces is None else namespaces))
        unknown = set(self.namespaces) - set(NAMESPACES)
        if unknown or not self.namespaces:
            raise ValueError(f"invalid resource namespace selection: {self.namespaces}")
        self._stack = None
        self._io_lock = threading.Lock()

    def __enter__(self):
        if self._stack is not None:
            raise RuntimeError("mount is already open")
        self._stack = ExitStack()
        self._loose = {name: {} for name in self.namespaces}
        self._packs = {}
        self._pack_paths = {}
        self._names = {}
        self._children = {}
        self._directory_mode = self.root.is_dir()
        try:
            if self._directory_mode:
                top = set(os.listdir(self.root))
                if not top.intersection({"mb", "mb.dpk", "dynamicmb", "script", "script.dpk", "resource"}):
                    raise ValueError(f"directory has no world resource roots: {self.root}")
                for ns in self.namespaces:
                    if ns in PACKS:
                        path = self._exact_disk_path(self.root, PACKS[ns])
                        if path is not None and path.is_file():
                            self._pack_paths[ns] = path
            else:
                self._scan_archive()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, exc, tb):
        try:
            self._stack.close()
        finally:
            self._stack = None
            self._packs.clear()
            self._pack_paths.clear()
            self._loose.clear()
            self._names.clear()
            self._children.clear()

    @staticmethod
    def _confined(base, name):
        path = (base / name).resolve()
        if not path.is_relative_to(base):
            raise ValueError(f"resource path escapes its root: {name!r}")
        return path

    @staticmethod
    def _is_link(path):
        return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())

    def _exact_disk_path(self, base, name):
        # A normal Path.exists() on Windows accepts mismatching case and aliases
        # such as a trailing dot. Match actual directory entries componentwise.
        current = base
        for part in name.split("/"):
            key = str(current)
            if key not in self._children:
                try:
                    self._children[key] = set(os.listdir(current))
                except (FileNotFoundError, NotADirectoryError):
                    return None
            if part not in self._children[key]:
                return None
            current = current / part
            if self._is_link(current):
                return None
        return self._confined(base, name)

    def _scan_archive(self):
        # Never unpack member paths onto the filesystem. Three fixed pack names
        # and one temporary spool suffice for random reads after a single pass.
        scratch = Path(self._stack.enter_context(tempfile.TemporaryDirectory(prefix="world-mount-")))
        self._spool = self._stack.enter_context(tempfile.TemporaryFile(dir=scratch))
        pack_ns = {path: ns for ns, path in PACKS.items()}
        prefixes = [(ns, LOOSE[ns] + "/") for ns in self.namespaces if ns in LOOSE]
        saw_world = False
        with tarfile.open(self.root, "r|gz") as archive:
            for member in archive:
                if not member.isfile() or not member.name.startswith(self.archive_prefix):
                    continue
                saw_world = True
                relative = member.name[len(self.archive_prefix):]
                if relative in pack_ns:
                    ns = pack_ns[relative]
                    if ns in self.namespaces:
                        if ns in self._pack_paths:
                            raise ValueError(f"duplicate pack in archive: {relative}")
                        path = scratch / (ns + ".dpk")
                        with archive.extractfile(member) as src, path.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                        self._pack_paths[ns] = path
                    continue
                for ns, prefix in prefixes:
                    if relative.startswith(prefix):
                        name = resource_path(relative[len(prefix):])
                        if name in self._loose[ns]:
                            raise ValueError(f"duplicate loose resource: {ns}/{name}")
                        with archive.extractfile(member) as src:
                            raw = src.read()
                        encoded = zlib.compress(raw, level=1) if len(raw) >= 1024 else raw
                        compressed = len(encoded) < len(raw)
                        data = encoded if compressed else raw
                        self._loose[ns][name] = (self._spool.tell(), len(data), compressed, int(member.mtime // 1))
                        self._spool.write(data)
                        break
        if not saw_world:
            raise ValueError(f"archive has no files under {self.archive_prefix}")

    def _check(self, namespace):
        if self._stack is None:
            raise RuntimeError("use WorldResources inside a with statement")
        if namespace not in self.namespaces:
            raise KeyError(f"resource namespace is not mounted: {namespace!r}")

    def _pack(self, namespace):
        if namespace not in self._pack_paths:
            return None
        if namespace not in self._packs:
            pack = Dpk(self._pack_paths[namespace])
            self._packs[namespace] = (pack, directory(pack))
        return self._packs[namespace]

    def _disk_names(self, namespace):
        if namespace not in LOOSE:
            return
        prefix = LOOSE[namespace]
        base = self._exact_disk_path(self.root, prefix)
        if base is None:
            return
        if not base.is_dir():
            raise NotADirectoryError(base)

        def fail(error):
            raise error

        for folder, dirs, files in os.walk(base, onerror=fail):
            dirs[:] = [d for d in dirs if not self._is_link(Path(folder) / d)]
            for filename in files:
                path = Path(folder) / filename
                name = resource_path(path.relative_to(base).as_posix())
                if (f"{prefix}/{name}" not in PACKS.values()
                        and not self._is_link(path) and path.is_file()):
                    self._loose[namespace][name] = path
                    yield name

    def names(self, namespace):
        self._check(namespace)
        if namespace not in self._names:
            paths = set(self._disk_names(namespace) if self._directory_mode else self._loose[namespace])
            mounted = self._pack(namespace)
            if mounted:
                paths.update(mounted[1])
            self._names[namespace] = tuple(sorted(paths))
        return self._names[namespace]

    def read(self, namespace, path):
        self._check(namespace)
        path = resource_path(path)
        if namespace in LOOSE:
            origin = f"{LOOSE[namespace]}/{path}"
            if self._directory_mode and origin not in PACKS.values():
                disk = self._loose[namespace].get(path)
                if disk is None and namespace not in self._names:
                    disk = self._exact_disk_path(self.root, origin)
                if disk is not None:
                    try:
                        with self._confined(self.root, origin).open("rb") as stream:
                            data = stream.read()
                            mtime = os.fstat(stream.fileno()).st_mtime_ns // 1_000_000_000
                        return MountedResource(namespace, path, data, "disk", origin, mtime_seconds=mtime)
                    except (FileNotFoundError, NotADirectoryError):
                        pass
            elif not self._directory_mode and path in self._loose[namespace]:
                pos, size, compressed, mtime = self._loose[namespace][path]
                with self._io_lock:
                    self._spool.seek(pos)
                    raw = self._spool.read(size)
                return MountedResource(namespace, path, zlib.decompress(raw) if compressed else raw,
                                       "disk", origin, mtime_seconds=mtime)
        return self.read_packed(namespace, path)

    def read_packed(self, namespace, path):
        """Read a packed member including one shadowed by an effective loose file."""
        self._check(namespace)
        path = resource_path(path)
        mounted = self._pack(namespace)
        if mounted and path in mounted[1]:
            pack, entries = mounted
            block = entries[path]
            return MountedResource(namespace, path, pack.extract(block), "pack",
                                   f"{PACKS[namespace]}!/{path}", block)
        raise FileNotFoundError(f"{namespace}/{path}")
