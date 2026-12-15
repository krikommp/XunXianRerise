"""Resolve offline world scene data through main table 123 and the scene mount."""

from bisect import bisect_left
from dataclasses import asdict, dataclass
from types import MappingProxyType
from xml.etree.ElementTree import Element

from world_data import load_scene
from read_table import parse_int, resource_path
from scene_resources import TerrainHeight, describe_scene_resource
from table_loader import TableManager


COMPONENT_PATHS = MappingProxyType({
    "mark": "mark.xml",
    "height": "area/height.float",
    "drt": "area/recttree.drt",
    "dar": "area/relation.dar",
    "sitelist": "area/sitelist.txt",
})
NAVIGATION_PATHS = tuple(COMPONENT_PATHS[name] for name in ("height", "drt", "sitelist", "dar"))


class MissingSceneComponent(FileNotFoundError):
    def __init__(self, scene, directory, path, reason):
        self.directory = directory
        self.path = path
        self.reason = reason
        super().__init__(f"scene {scene}: resource/scn/{directory}/{path} ({reason})")


class InvalidSceneComponent(ValueError):
    def __init__(self, scene, directory, path, detail):
        self.path = path
        super().__init__(f"scene {scene}: resource/scn/{directory}/{path}: {detail}")


@dataclass(frozen=True)
class SceneEntry:
    scene_id: int
    directory: str
    scene_type: int


@dataclass(frozen=True)
class LoadedScene:
    """Parsed objects shared by repeated loads of this ID. Treat them as read-only."""

    entry: SceneEntry
    mark: Element
    terrain: TerrainHeight


@dataclass(frozen=True)
class LoadedNavigation:
    """Mode-0 navigation input, in loader request order, usable after mount close."""

    entry: SceneEntry
    requests: tuple[str, ...]
    components: MappingProxyType
    sources: MappingProxyType
    unreferenced_meshes: tuple[str, ...]

    def summary(self):
        return {
            "scope": "offline_mode0_navigation_resources",
            "entry": asdict(self.entry),
            "requests": self.requests,
            "components": {path: describe_scene_resource(obj) for path, obj in self.components.items()},
            "sites": self.components["area/sitelist.txt"]["sites"],
            "trailer": self.components["area/sitelist.txt"]["trailer"],
            "unreferenced_meshes": self.unreferenced_meshes,
            "sources": dict(self.sources),
        }


class SceneCatalog:
    """Read shared, static scene components on demand from a mounted snapshot."""

    def __init__(self, resources, manager=None, *, entries=None):
        if entries is None:
            if manager is None:
                manager = TableManager.load(lambda path: resources.read("mb", path), [123])
            table = manager.table(123)
            if table.registration.key_column != 1 or table.invalid_keys or table.ambiguous:
                raise ValueError(f"table 123 requires unique integer IDs in column 1 "
                                 f"(key column {table.registration.key_column}, "
                                 f"{table.invalid_keys} invalid, duplicates {sorted(table.ambiguous)})")
            entries = {}
            for scene_id, row in table.by_key.items():
                try:
                    directory = resource_path(row.cells[0])
                    scene_type = parse_int(row.cells[3])
                except (IndexError, ValueError) as exc:
                    raise ValueError(f"invalid scene {scene_id} in {row.path} line {row.line}: {exc}") from exc
                entries[scene_id] = SceneEntry(scene_id, directory, scene_type)

        self.entries = MappingProxyType(entries)
        self._resources = resources
        self._all_names = None
        self._members = {}
        self._components = {}
        self.sources = {}
        self._loaded = {}

    def lookup(self, scene_id):
        if type(scene_id) is not int:
            raise TypeError("scene ID must be an integer")
        try:
            return self.entries[scene_id]
        except KeyError as exc:
            raise KeyError(f"unknown scene ID {scene_id} in table 123") from exc

    def preload_candidates(self):
        """The PreLoadScn branch selects column 3 values 1 and 33."""
        return tuple(entry for entry in self.entries.values() if entry.scene_type in (1, 33))

    def _directory(self, scene):
        return resource_path(scene) if isinstance(scene, str) else self.lookup(scene).directory

    def members(self, scene):
        """Return exact, sorted, directory-relative paths for an ID or directory."""
        directory = self._directory(scene)
        if directory in self._members:
            return self._members[directory]
        if self._all_names is None:
            self._all_names = self._resources.names("scn")
        prefix = directory + "/"
        paths = []
        for i in range(bisect_left(self._all_names, prefix), len(self._all_names)):
            name = self._all_names[i]
            if not name.startswith(prefix):
                break
            paths.append(name[len(prefix):])
        self._members[directory] = tuple(paths)
        return self._members[directory]

    def component_status(self, scene, name_or_path):
        """Report availability independently of decoding.

        missing_directory means no file in the mount has that directory prefix.
        The file inventory does not distinguish an empty directory from an absent one.
        """
        path = resource_path(COMPONENT_PATHS.get(name_or_path, name_or_path))
        members = self.members(scene)
        if not members:
            return "missing_directory"
        return "available" if path in members else "missing_component"

    def load_component(self, scene, name_or_path):
        """Load a named component or an exact member path, e.g. area/01010.dnm.

        A scene may be an integer ID or an exact directory name. The names mark,
        height, drt, dar and sitelist resolve to mode-0 files. Successful results
        share one object per file across IDs and remain usable after mount close.
        """
        directory = self._directory(scene)
        suffix = resource_path(COMPONENT_PATHS.get(name_or_path, name_or_path))
        path = f"{directory}/{suffix}"
        if path in self._components:
            return self._components[path]
        members = self.members(directory)
        try:
            decoded = load_scene(self._resources, path, sources=self.sources)
        except FileNotFoundError as exc:
            reason = "missing_component" if members else "missing_directory"
            raise MissingSceneComponent(scene, directory, suffix, reason) from exc
        except ValueError as exc:
            raise InvalidSceneComponent(scene, directory, suffix, str(exc)) from exc
        self._components[path] = decoded
        if suffix not in members:
            # A loose member became readable after its directory was enumerated.
            self._members[directory] = tuple(sorted((*members, suffix)))
        return decoded

    def load(self, scene_id):
        """Load mode-0 mark and height data. Only a fully decoded scene is cached."""
        entry = self.lookup(scene_id)
        if scene_id not in self._loaded:
            mark = self.load_component(scene_id, "mark")
            terrain = self.load_component(scene_id, "height")
            self._loaded[scene_id] = LoadedScene(entry, mark, terrain)
        return self._loaded[scene_id]

    def load_navigation(self, scene_id, *, attempts=None):
        """Read height, rectangles, listed meshes, then relations. Stop at the first failure."""
        entry = scene_id if isinstance(scene_id, SceneEntry) else self.lookup(scene_id)
        selector = entry.directory if isinstance(scene_id, SceneEntry) else scene_id
        height, rect, site_list, relation = NAVIGATION_PATHS
        loaded = {}

        def read(path):
            try:
                loaded[path] = self.load_component(selector, path)
            except (MissingSceneComponent, InvalidSceneComponent) as exc:
                if attempts is not None:
                    reason = exc.reason if isinstance(exc, MissingSceneComponent) else "invalid_component"
                    attempts.append({"path": path, "status": reason})
                raise
            if attempts is not None:
                summary = describe_scene_resource(loaded[path])
                attempts.append({"path": path, "status": summary.get("status", "parsed"),
                                 "source": dict(self.sources["scn", f"{entry.directory}/{path}"])})

        for path in (height, rect, site_list):
            read(path)
        meshes = tuple(f"area/{site['id']}.dnm" for site in loaded[site_list]["sites"])
        for path in (*meshes, relation):
            read(path)
        extras = tuple(path for path in self.members(selector) if path not in loaded
                       and path.startswith("area/") and path.count("/") == 1 and path.endswith(".dnm"))
        sources = {path: dict(self.sources["scn", f"{entry.directory}/{path}"]) for path in loaded}
        return LoadedNavigation(entry, (height, rect, site_list, *meshes, relation),
                                MappingProxyType(loaded), MappingProxyType(sources), extras)
