"""Connect an isolated UDP gateway to a fully constructed resource scene."""

import math
import secrets
import time
from collections import Counter
from dataclasses import replace
from npc_free_point import OFFSETS, search_cells
from read_table import parse_float, parse_int, typed_value
from refresh_marker_navigation import (mesh_line_points, resolve_refresh_marker, skill_ground_point,
                                       test_mesh_line, test_rectangle_line)
from resident_scene_state import plan_saved_entry, resolve_scene_entry, resolve_scene_placement

EMOTE_TABLE = 24
IDLE_MOVEMENT_TABLE = 35
SOCIAL_SKILL_TABLES = (181, 182, 183)


def configured_idle_actions(manager):
    actions = {}
    for action, row in manager.table(EMOTE_TABLE).by_key.items():
        if len(row.cells) < 3:
            continue
        definition = -parse_int(row.cells[2].strip() or "0")
        if definition > 0:
            unlock = row.cells[10].strip() if len(row.cells) > 10 else ""
            actions[action] = (definition, parse_int(unlock or "0"))
    definitions = {definition: set() for definition, _ in actions.values()}
    for row in manager.table(IDLE_MOVEMENT_TABLE).records:
        key = row.cells[0].strip()
        if len(row.cells) > 1 and key.isdecimal() and int(key) in definitions:
            values = tuple(typed_value(row.cells[1], 4))
            definitions[int(key)].add(values)
    result = {}
    for action, (definition, unlock) in actions.items():
        values = definitions[definition]
        if len(values) == 1:
            params, = values
            if len(params) == 5 and all(0 <= value <= 65535 for value in params):
                result[action] = (unlock, params)
    return result


def configured_social_actions(manager):
    groups, methods, events = (manager.table(key) for key in SOCIAL_SKILL_TABLES)
    metres_per_yard = parse_float(manager.table(23).row(3).cells[1])
    actions = {}
    for action, row in manager.table(EMOTE_TABLE).by_key.items():
        skill = parse_int(row.cells[2].strip() or "0") if len(row.cells) >= 3 else 0
        if skill <= 0:
            continue
        try:
            group = groups.row(skill).cells
            stages = typed_value(group[2], 4)
            if len(stages) != 1 or any(parse_int(value.strip() or "0") for value in group[20:22]):
                continue
            method = methods.row(stages[0]).cells
            duration = parse_int(method[6])
            reach = parse_int(method[10]) * metres_per_yard
            triggers = typed_value(method[2], 4) if method[2].strip() else ()
            if (method[8] != "65569" or not 0 < duration <= 65535 or not 0 <= reach < 4096
                    or any(events.row(key).cells[2] != "30007" for key in triggers)):
                continue
        except (LookupError, ValueError):
            continue
        unlock = row.cells[10].strip() if len(row.cells) > 10 else ""
        actions[action] = (parse_int(unlock or "0"), skill, duration, reach)
    return actions


class GatewayScene:
    def __init__(self, scene, construction, objects, gzs_index, *, client_attribute_ids=(), entry_script=None,
                 starter_tables=None, item_use=None, trial_combat=None, idle_actions=None, social_actions=None):
        self.scene = scene
        self.construction = construction
        self.object_count = len(objects.objects)
        # Preserve the startup placements. A corpse and its successor can
        # occupy the scene at the same time under different object IDs.
        self.refresh_objects = dict(objects.objects)
        self.practice_orb = next((o for o in self.refresh_objects.values() if o.get('practice_restore')), None)
        self.orb_ready_at = 0
        self.practice_sentries = any(obj.get("practice_sentry") for obj in self.refresh_objects.values())
        self.pending_respawns = {}
        self._death_regions = None
        self._return_markers = None
        self._refresh = objects
        self.gzs_index = gzs_index
        self.client_attribute_ids = frozenset(client_attribute_ids)
        self.entry_script = entry_script
        self.starter_tables = starter_tables
        self.item_use = item_use
        self.trial_combat = trial_combat
        self.idle_actions = idle_actions or {}
        self.social_actions = social_actions or {}
        self.members = {}
        self.player_auto_ids = {}
        self.next_player_auto_id = max(objects.objects, default=0) + 1

    def ground_position(self, session, xyz):
        self._check_route(session)
        x, _, z = xyz
        if not (math.isfinite(x) and math.isfinite(z) and 0 <= x < 4096 and 0 <= z < 4096):
            raise ValueError("position is outside the scene")
        return [x, float(self.scene.components["height"].height(x, z)), z]

    def enter_position(self, session, xyz):
        self._check_entry(session)
        self._check_route(session)
        return resolve_scene_placement(self.scene, xyz)["xyz"]

    def move_position(self, session, xyz):
        self._check_route(session)
        x, y, z = xyz
        if y == 0 and session.position_xyz is not None:
            y = session.position_xyz[1]
        return resolve_scene_placement(self.scene, (x, y, z))["xyz"]

    def approach_path(self, session, origin, destination):
        self._check_route(session)
        if resolve_scene_placement(self.scene, origin)["navigation_kind"] == "mesh_bound":
            return mesh_line_points(self.scene.navigation, origin, destination)
        return origin, destination

    def straight_ground_move(self, session, origin, destination):
        self._check_route(session)
        return self._ground_segment(origin, destination)

    def _ground_segment(self, origin, destination):
        placement = resolve_scene_placement(self.scene, destination)
        navigation = int(placement["navigation_id"], 16)
        if placement["navigation_kind"] == "mesh_bound":
            if test_mesh_line(self.scene.navigation, origin, placement["xyz"]):
                return placement["xyz"], navigation
            raise ValueError("movement crosses an unavailable triangle path")
        if resolve_scene_placement(self.scene, origin)["navigation_kind"] != "rectangle_bound":
            raise ValueError("ground transition requires a resolved portal")
        tree = self.scene.navigation.components.get("area/recttree.drt")
        x, _, z = origin
        target_x, _, target_z = placement["xyz"]
        start = tree.area_of(x, z) if tree is not None else None
        branch, end = test_rectangle_line(tree, start, x, z, target_x, target_z)
        if end is None or end.area_id != navigation:
            raise ValueError(f"movement path unavailable: {branch}")
        return placement["xyz"], navigation

    def _check_route(self, session):
        if session.scene_id != self.scene.entry.scene_id or session.gzs_index != self.gzs_index:
            raise ValueError("scene is not ready on this line")

    def _check_entry(self, session):
        if self.has_character(session.character_id):
            raise ValueError("character already has a world owner")
        if self.next_player_auto_id > 65535:
            raise ValueError("scene player IDs exhausted")

    def has_character(self, character_id):
        return character_id in self.members

    def resolve_entry(self, xyz):
        return resolve_scene_entry(self.scene, self._refresh, (row[1] for row in self.members.values()), xyz)

    def death_area(self, xyz):
        from mark_region_query import query_mark_region
        from scene_mark_regions import mark_regions

        if self._death_regions is None:
            self._death_regions = mark_regions(self.scene.components["mark"], None)
        winner = query_mark_region(self._death_regions, *xyz, 0)["winner"]
        if winner and winner["area_id"] in self.construction["area_list_ids"]:
            return winner["area_id"]
        return 0

    def _markers(self, alias):
        if self._return_markers is None:
            from area_query import build_mark_aliases
            self._return_markers = build_mark_aliases(self.scene.components["mark"], "mark.xml")
        return self._return_markers.get(alias, ())

    def script_portal(self, alias):
        # Script_GetPortal reads the head of GetPoints. Same-name
        # markers are inserted at the head in XML order.
        markers = self._markers(alias)
        if markers:
            return resolve_scene_placement(self.scene, markers[-1]["position"])["xyz"]

    def revival_position(self, area):
        if not area or area not in self.construction["area_list_ids"]:
            raise ValueError("unregistered death area")
        row = self.trial_combat.manager.table(121).row(area).cells
        if (parse_int(row[18].strip() or "0") not in (0, self.scene.entry.scene_id) or not row[19].strip()):
            raise ValueError("no same-scene return portal")
        markers = self._markers(row[19].strip())
        if not markers and self.practice_sentries and area in (2200, 2201):
            # Scene 133 lacks the playerfuhuodian marker referenced by these subareas.
            markers = self._markers("playerbegin")
        if not markers:
            raise ValueError("missing return portal")
        return resolve_scene_placement(self.scene, secrets.choice(markers)["position"])

    def prepare_saved_entry(self, session, blob, fallback_xyz):
        self._check_route(session)
        self._check_entry(session)
        fallback = None if fallback_xyz is None else (session.scene_id, fallback_xyz)
        return plan_saved_entry({session.scene_id: self}, blob, character_id=session.character_id,
                                account_id=session.account_id, fallback=fallback)

    def skill_ground(self, session, point, hint):
        self._check_route(session)
        return skill_ground_point(self.scene.navigation, point, hint, session.position_xyz)

    def preview_navigation_id(self, xyz):
        receipt = resolve_refresh_marker(self.scene.navigation, {"distance": 0},
                                         {"position": xyz, "yaw_raw": "0"})
        if receipt["status"] not in ("rectangle_bound", "mesh_bound"):
            raise ValueError(f"preview player has no resolved navigation ID: {receipt['status']}")
        return int(receipt["navigation_id"], 16)

    def social_target(self, requested, session):
        kind = session.preview_visible.get(requested)
        if kind == "npc":
            target = self.refresh_objects[requested]
            x, z = target["position_xz"]
            return requested, (x, target["ground_height"], z), int(target["navigation_id"], 16), target["template_id"]
        if kind == "player":
            for char_id, auto_id in self.player_auto_ids.items():
                if auto_id == requested:
                    xyz = self.members[char_id][1]
                    return requested, xyz, self.preview_navigation_id(xyz), None
        xyz = session.position_xyz
        return self.player_auto_ids[session.character_id], xyz, self.preview_navigation_id(xyz), None

    def update_member(self, session, xyz):
        if session.character_id not in self.members:
            self.player_auto_ids[session.character_id] = self.next_player_auto_id
            self.next_player_auto_id += 1
        self.members[session.character_id] = (session.client_id, tuple(xyz))

    def schedule_respawn(self, target, crystal, now):
        obj = self.refresh_objects[target]
        origin = self._refresh.objects[obj.get("spawn_source", target)]
        self.pending_respawns[target] = now + crystal.respawn_seconds, origin, crystal

    def _spawn_position(self, origin):
        x, z = origin["position_xz"]
        position = (x, origin["ground_height"], z)
        counts = Counter((int(obj["position_xz"][0]), int(obj["position_xz"][1]))
                         for obj in self.refresh_objects.values())
        counts.update((int(px), int(pz)) for _, (px, _, pz) in self.members.values())
        if counts[int(x), int(z)]:
            for cx, cz in search_cells(int(x), int(z)):
                count = counts[cx, cz]
                if count >= len(OFFSETS):
                    continue
                dx, dz = OFFSETS[count]
                candidate = (cx + dx, position[1], cz + dz)
                try:
                    return self._ground_segment(position, candidate)
                except (ValueError, LookupError):
                    continue
        return position, int(origin["navigation_id"], 16)

    def respawn_due(self, now):
        for old, (deadline, origin, previous) in tuple(self.pending_respawns.items()):
            if now < deadline or self.next_player_auto_id > 65535:
                continue
            position, navigation = self._spawn_position(origin)
            target = self.next_player_auto_id
            self.next_player_auto_id += 1
            self.refresh_objects[target] = dict(origin, object_id=target, spawn_source=origin["object_id"],
                                                position_xz=(position[0], position[2]), ground_height=position[1],
                                                navigation_id=hex(navigation))
            crystal = replace(previous, object_id=target, position=position, navigation=navigation,
                              health=previous.max_health, owner=None, looted=False, remove_at=None)
            crystal.generation = previous.generation + 1
            crystal.start_state_clock(now)
            self.trial_combat.crystals[target] = crystal
            del self.pending_respawns[old]
            yield target

    def leave(self, session):
        if (member := self.members.get(session.character_id)) and member[0] == session.client_id:
            del self.members[session.character_id]
            del self.player_auto_ids[session.character_id]
            if self.trial_combat is not None:
                self.trial_combat.release_uncollected_loot(session.character_id, time.monotonic())

    def snapshot(self):
        return {"scene_id": self.scene.entry.scene_id, "gzs_index": self.gzs_index,
                "instance_id": self.construction["instance_id"],
                "area_ids": self.construction["area_list_ids"], "object_count": len(self.refresh_objects),
                "members": [{"character_id": character_id, "client_id": client_id, "xyz": list(xyz),
                             "object_auto_id": self.player_auto_ids[character_id]}
                            for character_id, (client_id, xyz) in self.members.items()]}
