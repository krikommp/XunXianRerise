"""Isolated mutable navigation door slots over decoded, read-only scene resources."""

from scene_resources import dnm_door_records, dnm_member


EMPTY_NEIGHBOR = 0xffffffff


class SceneDoorState:
    def __init__(self, navigation):
        self.navigation = navigation
        self._neighbors = {}

    def mesh_with_current_neighbors(self, path, mesh):
        if path not in self._neighbors:
            return mesh
        return {**mesh, "neighbors": self._neighbors[path]}

    def _matching_doors(self, mesh_id, name):
        prefixes = self.navigation.components["area/sitelist.txt"]["door_prefixes"].get(mesh_id, ())
        mesh = self.navigation.components[dnm_member(mesh_id)]
        return [record for record in dnm_door_records(mesh, prefixes) if name in record["effective_names"]]

    def door_by_name(self, name, *, closed=None):
        matches = []
        for path in self.navigation.requests:
            if path.endswith(".dnm"):
                mesh_id = path.removeprefix("area/").removesuffix(".dnm")
                if self._matching_doors(mesh_id, name):
                    matches.append(mesh_id)
        if len(matches) != 1:
            raise LookupError("door name must identify one loaded mesh")
        return self.door(matches[0], name, closed=closed)

    def door(self, mesh_id, name, *, closed=None):
        path = dnm_member(mesh_id)
        mesh = self.navigation.components.get(path)
        if mesh is None:
            raise LookupError(f"mesh {mesh_id!r} is not loaded")
        matches = self._matching_doors(mesh_id, name)
        if not matches:
            raise LookupError("door is not loaded for this mesh")
        if len(matches) != 1 or matches[0]["pair_state"] != "shared_edge":
            raise ValueError("door does not identify one valid shared edge")
        first, second = matches[0]["slots"]
        ends = ((first["face"], first["slot"], second["face"]),
                (second["face"], second["slot"], first["face"]))
        if closed is not None:
            if path not in self._neighbors:
                self._neighbors[path] = list(mesh["neighbors"])
            neighbors = self._neighbors[path]
            for face, slot, peer in ends:
                row = list(neighbors[face])
                row[slot] = EMPTY_NEIGHBOR if closed else peer
                neighbors[face] = tuple(row)
        neighbors = self.mesh_with_current_neighbors(path, mesh)["neighbors"]
        return {"mesh_id": mesh_id, "name": name,
                "open": all(neighbors[face][slot] == peer for face, slot, peer in ends),
                "slots": [{"face": face, "slot": slot, "target": neighbors[face][slot]} for face, slot, _ in ends],
                "face_neighbors": [list(neighbors[face]) for face, _, _ in ends]}
