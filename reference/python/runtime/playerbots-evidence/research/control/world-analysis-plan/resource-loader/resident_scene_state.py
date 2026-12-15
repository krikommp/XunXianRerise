"""Protocol-independent player membership and spatial queries for a built scene."""

import math
from collections import Counter

from player_save_codec import PlayerSaveError, decode_player_save
from refresh_marker_navigation import resolve_refresh_marker, test_rectangle_line
from scene_refresh_objects import find_rectangle_free_point


def resolve_scene_placement(scene, xyz):
    if not isinstance(xyz, (list, tuple)) or len(xyz) != 3:
        raise ValueError("placement requires three coordinates")
    if any(type(value) not in (int, float) or not -65536 <= value <= 65536 for value in xyz):
        raise ValueError("invalid placement coordinates")
    x, _, z = xyz
    if not (0 <= x < 4096 and 0 <= z < 4096):
        raise ValueError("placement is outside the map")
    resolved = resolve_refresh_marker(scene.navigation, {"distance": 0}, {"position": xyz, "yaw_raw": "0"})
    if resolved["status"] == "rectangle_bound" and resolved["rectangle"]["state"] == 1:
        ground = resolved.get("terrain_height_at_portal_xz")
    elif resolved["status"] == "mesh_bound":
        ground = resolved["mesh_face"]["height"]
    else:
        raise ValueError(f"placement navigation unavailable: {resolved['status']}")
    if ground is None or not math.isfinite(ground):
        raise ValueError("placement height unavailable")
    px, pz = resolved["portal_xz"]
    return {"xyz": [px, ground, pz], "navigation_id": resolved["navigation_id"],
            "navigation_kind": resolved["status"]}


def resolve_scene_entry(scene, refresh_objects, occupied_positions, xyz):
    placement = resolve_scene_placement(scene, xyz)
    if placement["navigation_kind"] != "rectangle_bound":
        return placement
    x, _, z = placement["xyz"]
    cells = Counter(tuple(row["cell"]) for row in refresh_objects.spatial.values())
    cells.update((int(px), int(pz)) for px, _, pz in occupied_positions)
    point = find_rectangle_free_point(scene.navigation, placement["navigation_id"], x, z,
                                      cells, keep_empty_origin=True)
    if point is None:
        raise ValueError("entry rectangle is unavailable")
    adjusted_x, adjusted_z, _, navigation_id, height, trace = point
    return {**placement, "xyz": [adjusted_x, height, adjusted_z], "navigation_id": navigation_id,
            "entry_free_point": trace}


class ResidentSceneState:
    def __init__(self, scene, refresh_objects):
        self.scene = scene
        self.refresh_objects = refresh_objects
        self._members = {}
        self._member_ids = {}
        self._next_member_id = 1

    @staticmethod
    def _snapshot(player):
        return {**player, "xyz": list(player["xyz"])}

    def members(self):
        return [self._snapshot(player) for player in self._members.values()]

    def has_character(self, character_id):
        return character_id in self._member_ids

    def enter(self, character_id, xyz):
        return self._enter(character_id, resolve_scene_placement(self.scene, xyz))

    def _enter(self, character_id, placement):
        if type(character_id) is not int or not 0 < character_id < 2**64:
            raise ValueError("invalid character ID")
        if character_id in self._member_ids:
            raise ValueError("character already entered this instance")
        member_id = self._next_member_id
        self._next_member_id += 1
        self._member_ids[character_id] = member_id
        player = {"member_id": member_id, "character_id": character_id, **placement}
        self._members[member_id] = player
        return self._snapshot(player)

    def resolve_entry(self, xyz):
        return resolve_scene_entry(self.scene, self.refresh_objects,
                                   (row["xyz"] for row in self._members.values()), xyz)

    def move(self, member_id, xyz):
        player = self._members[member_id]
        placement = resolve_scene_placement(self.scene, xyz)
        if player["navigation_kind"] != "rectangle_bound" or placement["navigation_kind"] != "rectangle_bound":
            raise ValueError("movement requires supported rectangular navigation")
        tree = self.scene.navigation.components["area/recttree.drt"]
        x, _, z = player["xyz"]
        target_x, _, target_z = placement["xyz"]
        start = tree.area_of(x, z)
        if start is None or start.area_id != int(player["navigation_id"], 16):
            raise ValueError("member origin no longer resolves")
        branch, end = test_rectangle_line(tree, start, x, z, target_x, target_z)
        if end is None or end.area_id != int(placement["navigation_id"], 16):
            raise ValueError(f"movement path unavailable: {branch}")
        updated = {**player, **placement}
        self._members[member_id] = updated
        return self._snapshot(updated)

    def leave(self, member_id):
        player = self._members.pop(member_id)
        del self._member_ids[player["character_id"]]
        return player

    def nearby(self, member_id, radius):
        if type(radius) not in (int, float) or not 0 <= radius <= 4096:
            raise ValueError("invalid query radius")
        observer = self._members[member_id]
        x, _, z = observer["xyz"]
        limit = radius * radius
        players = []
        for player in self._members.values():
            px, _, pz = player["xyz"]
            if player["member_id"] != member_id and (px - x)**2 + (pz - z)**2 <= limit:
                players.append(self._snapshot(player))
        objects = []
        for obj in self.refresh_objects.objects.values():
            ox, oz = obj["position_xz"]
            if (ox - x)**2 + (oz - z)**2 <= limit:
                objects.append({key: obj[key] for key in (
                    "object_id", "kind", "template_id", "appearance_id", "navigation_id", "area_id"
                )} | {"position_xz": [ox, oz]} | {key: obj[key] for key in ("ground_height", "state") if key in obj})
        return {"observer": self._snapshot(observer), "radius": radius, "players": players, "objects": objects}


def plan_saved_entry(scenes, blob, *, character_id, account_id, fallback=None):
    """Resolve a selected character's v11 landing without registering it."""
    saved = decode_player_save(blob)
    identity = saved["identity"]
    if (type(character_id) is not int or type(account_id) is not int or character_id <= 0 or account_id <= 0
            or identity.get("only_id") != character_id or identity.get("account_id") != account_id):
        raise PlayerSaveError("SAVED_CHARACTER_IDENTITY_MISMATCH")
    if any(world.has_character(character_id) for world in scenes.values()):
        raise PlayerSaveError("SAVED_CHARACTER_ALREADY_IN_WORLD")
    fields = saved["safe_fields"]
    scene_id = fields.get("scene_id")
    xyz = [fields.get(key) for key in ("last_pos_x", "last_pos_y", "last_pos_z")]
    # The save's line byte is historical. The caller supplies scenes on the selected line.
    saved_point = {"scene_id": scene_id, "xyz": xyz, "gzs_index": fields.get("gzs_index")}
    world = scenes.get(scene_id)
    reason = None
    if scene_id is None or None in xyz:
        reason = "saved_position_or_scene_missing"
    elif world is None:
        reason = "saved_scene_not_constructed"
    else:
        try:
            placement = world.resolve_entry(xyz)
        except ValueError:
            reason = "saved_position_unusable"
    if reason is not None:
        if fallback is None:
            raise PlayerSaveError("SAVED_LANDING_UNAVAILABLE", reason)
        scene_id, xyz = fallback
        world = scenes.get(scene_id)
        if world is None:
            raise PlayerSaveError("FALLBACK_SCENE_NOT_CONSTRUCTED")
        try:
            placement = world.resolve_entry(xyz)
        except ValueError as exc:
            raise PlayerSaveError("FALLBACK_POSITION_UNUSABLE", str(exc)) from exc
    free_point = placement.pop("entry_free_point", None)
    return {"status": "restored_saved_position" if reason is None else "fallback_safe_point",
            "scene_id": scene_id, "saved_point": saved_point, "reason": reason, "placement": placement,
            "free_point": free_point, "save_sha256": saved["stream_sha256"]}


def admit_saved_character(scenes, blob, *, character_id, account_id, fallback=None):
    """Admit a selected character to one constructed scene from its v11 save."""
    plan = plan_saved_entry(scenes, blob, character_id=character_id, account_id=account_id, fallback=fallback)
    player = scenes[plan["scene_id"]]._enter(character_id, plan.pop("placement"))
    return {**plan, "player": player}
