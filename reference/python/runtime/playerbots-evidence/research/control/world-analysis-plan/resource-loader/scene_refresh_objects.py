"""Register selected first-refresh objects in an isolated scene instance."""

from npc_free_point import OFFSETS, search_cells
from read_table import parse_int
from refresh_marker_navigation import _find_rectangle_id, test_rectangle_line
from still_door_init import still_door_request
from table_loader import AmbiguousRow, MissingRow, MissingTable


NPC_COMBAT_ATTRIBUTES_TABLE = 88


def _in_rect_bounds(node, x, z):
    return node.x <= x < node.x + node.width and node.z <= z < node.z + node.width


def find_rectangle_free_point(navigation_bundle, navigation_id, orig_x, orig_z, cell_counts,
                              *, keep_empty_origin=False):
    if navigation_bundle is None:
        return None
    tree = navigation_bundle.components.get("area/recttree.drt")
    sites = navigation_bundle.components.get("area/sitelist.txt")
    terrain = navigation_bundle.components.get("area/height.float")
    if tree is None or sites is None or terrain is None:
        return None
    depth = sites.get("trailer")
    if type(depth) is not int or not 0 <= depth <= 31:
        return None
    node = _find_rectangle_id(tree, int(navigation_id, 16))
    if node is None or node.state != 1 or (node.area_id & (1 << 62)) or not _in_rect_bounds(node, orig_x, orig_z):
        return None
    axis_size = 1 << depth
    ox, oz = int(orig_x), int(orig_z)
    rejected_cells = set()
    for cx, cz in search_cells(ox, oz):
        if not (0 <= cx < axis_size and 0 <= cz < axis_size) or (cx, cz) in rejected_cells:
            continue
        count = cell_counts.get((cx, cz), 0)
        if count > 3:
            continue
        if keep_empty_origin and count == 0 and (cx, cz) == (ox, oz):
            cand_x, cand_z = orig_x, orig_z
        else:
            dx, dz = OFFSETS[count]
            cand_x, cand_z = cx + dx, cz + dz
        if _in_rect_bounds(node, cand_x, cand_z):
            dest_node = node
            method = "same_rectangle_line"
        else:
            line_status, dest_node = test_rectangle_line(tree, node, orig_x, orig_z, cand_x, cand_z)
            if line_status not in ("same_rectangle", "crossed_rectangle") or dest_node is None:
                rejected_cells.add((cx, cz))
                continue
            method = "same_rectangle_line" if line_status == "same_rectangle" else "crossed_rectangle_line"
        try:
            height = terrain.height(cand_x, cand_z)
        except (LookupError, ValueError):
            rejected_cells.add((cx, cz))
            continue
        return cand_x, cand_z, [cx, cz], f"0x{dest_node.area_id:016x}", height, {
            "origin_cell": [ox, oz], "selected_cell": [cx, cz],
            "cell_count_before": count, "rejected_cells": len(rejected_cells), "method": method,
        }
    try:
        orig_height = terrain.height(orig_x, orig_z)
    except (LookupError, ValueError):
        return None
    return orig_x, orig_z, [ox, oz], navigation_id, orig_height, {
        "origin_cell": [ox, oz], "selected_cell": [ox, oz],
        "cell_count_before": cell_counts.get((ox, oz), 0),
        "rejected_cells": len(rejected_cells),
        "method": "exhausted_keep_origin",
    }


class SceneRefreshObjects:
    def __init__(self):
        self.objects = {}
        self.spatial = {}
        self._cell_counts = {}
        self.areas = {}
        self.completed = {}
        self.next_id = 1

    def query(self, area_id):
        return {
            "scene_objects": list(self.objects.values()),
            "spatial_objects": list(self.spatial.values()),
            "area_objects": [self.objects[key] for key in self.areas.get(area_id, ())],
        }

    def initialize(self, dispatch, tables, doors, *, fixture_navigation_id=None, reject_space=False,
                   navigation_bundle=None):
        records = dispatch["records"]
        if len(records) != 1 or records[0]["status"] != "dispatch_inputs" or len(records[0]["attempts"]) != 1:
            raise ValueError("first-refresh pilot requires one ordinary immediate attempt")
        record = records[0]
        attempt = record["attempts"][0]
        marker = attempt["source_marker"]
        navigation = attempt["marker_navigation"]
        if marker is None or marker["position"] is None or (
            attempt["arguments"]["distance"] > 0 and navigation["status"] != "rectangle_bound"
        ):
            raise ValueError("first-refresh pilot requires a resolved marker")
        return self.initialize_attempt(dispatch, record, attempt, 0, tables, doors,
                                       fixture_navigation_id=fixture_navigation_id, reject_space=reject_space,
                                       navigation_bundle=navigation_bundle)

    def initialize_attempt(self, dispatch, record, attempt, attempt_index, tables, doors,
                           *, fixture_navigation_id=None, reject_space=False, navigation_bundle=None):
        kind, area_id, refresh_key = dispatch["refresh_kind"], dispatch["area_id"], dispatch["refresh_key"]
        source = (kind, area_id, record["physical_line"], attempt_index)
        if source in self.completed:
            return {"state": "already_initialized", "object": self.objects[self.completed[source]]}
        marker = attempt["source_marker"]
        navigation = attempt["marker_navigation"]
        if navigation["status"] in ("rectangle_bound", "mesh_bound"):
            if fixture_navigation_id is not None:
                raise ValueError("fixture navigation ID cannot override a resolved archive ID")
            navigation_id = navigation["navigation_id"]
            navigation_source = "archive_mesh" if navigation["status"] == "mesh_bound" else "archive_rectangle"
        elif (kind == "still" and navigation["status"] == "mesh_candidate"
              and fixture_navigation_id is not None and 0 < fixture_navigation_id < 2**64):
            navigation_id = f"0x{fixture_navigation_id:016x}"
            navigation_source = "fixture_mesh_id"
        else:
            return {"state": "navigation_unresolved", "navigation": navigation}
        if navigation.get("portal_xz") is not None:
            x, z = navigation["portal_xz"]
        else:
            x, _, z = navigation["marker_xyz_float32"]
        template_id = attempt["arguments"]["template_id"]
        table_id = 87 if kind == "still" else 82
        try:
            template = tables.table(table_id).row(template_id)
            appearance_id = parse_int(template.cells[3 if kind == "still" else 5])
            appearance = tables.table(83).row(appearance_id)
        except (AmbiguousRow, MissingRow, MissingTable):
            return {"state": "object_definition_unavailable", "template_id": template_id}
        if kind == "npc":
            if navigation["status"] == "mesh_bound":
                height = (navigation.get("mesh_face") or {}).get("height")
                if height is None:
                    return {"state": "mesh_height_unavailable", "template_id": template_id}
            else:
                height = navigation.get("terrain_height_at_portal_xz")
                if height is None:
                    return {"state": "terrain_height_unavailable", "template_id": template_id}
        door_template = kind == "still" and parse_int(template.cells[4] or "0") == 7
        cell = [int(x), int(z)]
        cell_key = (cell[0], cell[1])
        free_point = None
        if kind == "npc" and self._cell_counts.get(cell_key, 0) > 0:
            if navigation["status"] == "rectangle_bound":
                resolved = find_rectangle_free_point(navigation_bundle, navigation_id, x, z, self._cell_counts)
            else:
                resolved = None
            if resolved is None:
                return {"state": "occupied_cell_branch_unavailable", "template_id": template_id}
            x, z, cell, navigation_id, height, free_point = resolved
            cell_key = (cell[0], cell[1])

        object_id = self.next_id
        self.next_id += 1
        obj = {
            "object_id": object_id, "kind": kind, "template_id": template_id, "template_line": template.line,
            "appearance_id": appearance_id, "appearance_line": appearance.line,
            "marker": marker, "navigation_id": navigation_id, "navigation_source": navigation_source,
            "position_xz": [x, z], "portal_yaw": navigation.get("portal_yaw"),
        }
        if kind == "npc":
            definition_level = parse_int(template.cells[2].strip() or "0")
            level = definition_level
            fight_id = parse_int(template.cells[4].strip() or "0")
            level_source = {"table_id": 82, "key": template_id, "column": 2}
            if fight_id:
                try:
                    fight = tables.table(NPC_COMBAT_ATTRIBUTES_TABLE).row(fight_id)
                    level = parse_int(fight.cells[1])
                except (AmbiguousRow, MissingRow, MissingTable, IndexError, ValueError):
                    pass
                else:
                    level_source = {"table_id": NPC_COMBAT_ATTRIBUTES_TABLE, "key": fight_id, "column": 1}
                    try:
                        total_mana = parse_int(fight.cells[25])
                    except (IndexError, ValueError):
                        pass
                    else:
                        obj["npc_initial_mana_ratio"] = 100 if total_mana > 0 else 0
            obj.update(ground_height=height, npc_name=template.cells[0], npc_level=level,
                       alias=attempt["arguments"].get("object_alias"),
                       npc_definition_level=definition_level, npc_level_source=level_source)
        if navigation.get("positive_distance"):
            obj["positive_distance"] = navigation["positive_distance"]
        if free_point is not None:
            obj["free_point_placement"] = free_point
        self.objects[object_id] = obj
        events = ["scene_index_added"]
        if reject_space:
            del self.objects[object_id]
            return {"state": "space_rejected", "object_id": object_id,
                    "events": [*events, "space_registration_rejected", "scene_index_removed"]}

        self.spatial[object_id] = {"object_id": object_id, "cell": cell}
        self._cell_counts[cell_key] = self._cell_counts.get(cell_key, 0) + 1
        events.append("space_registered")
        if door_template:
            obj["state"] = 0
            try:
                door = still_door_request(dispatch, record, attempt, tables)
            except (LookupError, ValueError) as exc:
                obj["door_initialization"] = {"applied": False, "detail": str(exc)}
            else:
                obj["state"] = door["initial_state"]
                events.append("still_state_written")
                try:
                    result = doors.door_by_name(door["name"], closed=door["closed"])
                except (LookupError, ValueError) as exc:
                    obj["door_initialization"] = {"applied": False, "request": door, "detail": str(exc)}
                else:
                    obj["door_initialization"] = {"applied": True, "request": door, "door": result}
                    events.append("door_state_applied")
        obj["area_id"] = area_id
        self.areas.setdefault(area_id, []).append(object_id)
        events.append("area_member_added")
        obj["refresh"] = {"key": refresh_key, "line": record["physical_line"],
                          "marker_ordinal": attempt["selected_marker_ordinal"]}
        if "fixed_respawn_seconds" in record:
            obj["refresh"]["fixed_respawn_seconds"] = record["fixed_respawn_seconds"]
        events.append("refresh_source_bound")
        self.completed[source] = object_id
        return {"state": "initialized", "object": obj, "events": events}
