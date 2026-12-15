"""Describe a loaded scene and read explicitly selected structural witnesses."""

from area_query import build_mark_aliases
from scene_navigation_bindings import navigation_bindings
from scene_resources import describe_scene_resource, dnm_face, dnm_member


HEIGHT = "area/height.float"
RECTANGLES = "area/recttree.drt"
RELATIONS = "area/relation.dar"
MARK = "mark.xml"


def indexed(values, index, label):
    if not 0 <= index < len(values):
        raise ValueError(f"{label} index is outside the loaded data")
    return values[index]


def height_cell(terrain, x, z):
    sample = {"member": HEIGHT, "xz": [x, z]}
    try:
        value = terrain.sample(x, z)
    except LookupError:
        return {**sample, "state": "tile_missing"}
    tile = x // 256, z // 256
    index = (x % 256) * 256 + z % 256
    raw = terrain.tiles[tile][index * 4:index * 4 + 4]
    skipped_tiles = sum(key < tile for key in terrain.tiles)
    offset = 4 + 12 * (tile[0] * 16 + tile[1] + 1) + 4 * (65536 * skipped_tiles + index)
    return {**sample, "state": "loaded", "tile": tile, "sample_index": index,
            "byte_offset": offset, "f32_le_hex": raw.hex(), "height": value}


def rect_node(tree, index):
    node = indexed(tree.nodes, index, "rectangle")
    return {"member": RECTANGLES, "index": index, "byte_offset": 3 + index * 16,
            "area_id_hex": f"0x{node.area_id:016x}",
            "xz": [node.x, node.z], "width": node.width, "state": node.state,
            "trailing_byte": tree.serialized_trailing_bytes[index], "child_count": len(node.children)}


def relation_edge(relations, index):
    start, end = indexed(relations.serialized_edges, index, "relation")
    return {"member": RELATIONS, "index": index, "byte_offset": 3 + index * 16,
            "endpoints_hex": [f"0x{start:016x}", f"0x{end:016x}"]}


def describe_scene(catalog, scene_id, *, heights=(), height_points=(), rectangles=(), mesh_faces=(), edges=(), markers=(),
                   bind_relations=False):
    navigation = catalog.load_navigation(scene_id)
    mark = catalog.load_component(scene_id, "mark")
    mark_origin = f"{navigation.entry.directory}/{MARK}"
    aliases = build_mark_aliases(mark, mark_origin)
    result = navigation.summary()
    result["scope"] = "offline_scene_resource_witnesses"
    result["request_order"] = [*result.pop("requests"), MARK]
    result["components"][MARK] = {**describe_scene_resource(mark), "marker_nodes": sum(map(len, aliases.values())),
                                   "distinct_aliases": len(aliases)}
    result["sources"][MARK] = dict(catalog.sources["scn", mark_origin])

    nav = navigation.components
    result["sitelist_lines_raw"] = nav["area/sitelist.txt"]["lines_raw"]
    samples = [height_cell(nav[HEIGHT], x, z) for x, z in heights]
    samples.extend({"member": HEIGHT, "xz": [x, z], "interpolation": "bilinear", "height": nav[HEIGHT].height(x, z)}
                   for x, z in height_points)
    samples.extend(rect_node(nav[RECTANGLES], index) for index in rectangles)
    samples.extend(relation_edge(nav[RELATIONS], index) for index in edges)
    for mesh_id, face_index in mesh_faces:
        path = dnm_member(mesh_id)
        if path not in nav:
            raise LookupError(f"mesh {mesh_id!r} was not requested by scene {scene_id}")
        mesh = nav[path]
        faces_start = 27 + 2 * len(mesh["links"]) + 12 * len(mesh["vertices"])
        face_at = faces_start + 12 * face_index
        samples.append({"member": path, "mesh_id": mesh_id, **dnm_face(mesh, face_index),
                        "face_byte_offset": face_at, "slots_byte_offset": face_at + 12 * len(mesh["faces"])})
    if markers:
        by_node = {node["node_number"]: (node, len(group), len(group) - ordinal - 1)
                   for group in aliases.values() for ordinal, node in enumerate(group)}
        for number in markers:
            if number not in by_node:
                raise ValueError("mark node number is outside the loaded XML")
            node, count, ordinal = by_node[number]
            samples.append({"member": MARK, **node, "same_alias_node_count": count, "native_reverse_ordinal": ordinal})
    result["samples"] = samples
    if bind_relations:
        result["relation_bindings"] = navigation_bindings(navigation)
    return result
