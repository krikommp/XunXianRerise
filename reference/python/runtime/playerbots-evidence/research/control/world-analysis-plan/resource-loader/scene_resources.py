"""Decode the structures observed in the server's resource/scn directory."""

import math
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import xml.etree.ElementTree as ET


# An isolated distribution may instead place these standalone source files
# beside this module. None of them loads a game binary.
_support = Path(__file__).resolve().parent.parent.parent / "agent-bot"
if Path(__file__).is_file() and _support.is_dir():
    sys.path.insert(0, str(_support))
from area_relations import AreaRelations
from recttree_rooted import RootedRectTree
from terrain_height import TerrainHeight


def _take(data, offset, size):
    end = offset + size
    if end > len(data):
        raise ValueError(f"truncated resource at offset {offset}: expected {size} bytes")
    return data[offset:end], end


def _records(data, offset, fmt, count):
    record = struct.Struct(fmt)
    view, end = _take(data, offset, record.size * count)
    return list(record.iter_unpack(view)), end


def _label(data, offset):
    length, end = _take(data, offset, 4)
    size = int.from_bytes(length, "little")
    if size > 1023:
        raise ValueError("DNM label exceeds the supported field length")
    value, end = _take(data, end, size)
    return bytes(value), end


def decode_dnm(raw):
    """Retain vertices, faces, serialized neighbors, bounds, logic and doors."""
    if len(raw) < 43 or raw[:3] != b"dnm":
        raise ValueError("invalid DNM header")
    version, flags, nv, nf, nl, nlogic, ndoor = struct.unpack_from("<HHIIIII", raw, 3)
    if (version, flags) != (1, 1):
        raise ValueError(f"unsupported DNM version/flags: {version}/{flags}")
    data = memoryview(raw)
    links, offset = _records(data, 27, "<H", nl)
    vertices, offset = _records(data, offset, "<fff", nv)
    faces, offset = _records(data, offset, "<III", nf)
    neighbors, offset = _records(data, offset, "<III", nf)
    bounds, offset = _records(data, offset, "<ffff", 1)
    if any(not all(map(math.isfinite, point)) for point in vertices + bounds):
        raise ValueError("nonfinite DNM coordinates")
    if any(len(set(face)) != 3 or max(face) >= nv for face in faces):
        raise ValueError("invalid DNM face vertex indices")

    nonreciprocal = []
    for face_index, adjacent in enumerate(neighbors):
        for neighbor in adjacent:
            if neighbor == 0xFFFFFFFF:
                continue
            if neighbor >= nf or len(set(faces[face_index]).intersection(faces[neighbor])) != 2:
                raise ValueError("invalid DNM neighbor or shared edge")
            if face_index not in neighbors[neighbor]:
                nonreciprocal.append((face_index, neighbor))

    logic, logic_offsets = [], []
    for _ in range(nlogic):
        logic_offsets.append(offset)
        value, offset = _take(data, offset, 4)
        first, offset = _label(data, offset)
        second, offset = _label(data, offset)
        logic.append((int.from_bytes(value, "little"), first, second))
    doors = []
    for _ in range(ndoor):
        label, offset = _label(data, offset)
        pair, offset = _records(data, offset, "<II", 1)
        doors.append((label, *pair[0]))
    if offset != len(data):
        raise ValueError(f"unconsumed DNM suffix: {len(data) - offset} bytes")
    return {"vertices": vertices, "faces": faces, "neighbors": neighbors, "bounds": bounds[0],
            "links": [link[0] for link in links], "logic": logic, "logic_offsets": logic_offsets, "doors": doors,
            "nonreciprocal_edges": nonreciprocal}


def dnm_member(mesh_id):
    if not re.fullmatch(r"[0-9a-fA-F]+", mesh_id):
        raise ValueError("mesh_id must be a hexadecimal scene mesh identifier")
    return f"area/{mesh_id}.dnm"


def dnm_logic_records(mesh):
    for index, ((face, first, second), offset) in enumerate(zip(mesh["logic"], mesh["logic_offsets"], strict=True)):
        yield {"record_index": index, "offset": offset, "face_index": face,
               "first_hex": first.hex(), "second_hex": second.hex()}


def dnm_face_logic(mesh, face_index):
    face_count = len(mesh["faces"])
    if type(face_index) is not int or not 0 <= face_index < face_count:
        raise ValueError("face_index is outside the loaded mesh")
    records, bad = [], []
    for record in dnm_logic_records(mesh):
        face = record["face_index"]
        if face >= face_count:
            bad.append({key: record[key] for key in ("record_index", "offset", "face_index")})
        elif face == face_index:
            records.append({key: value for key, value in record.items() if key != "face_index"})
    return {"face_index": face_index, "records": records, "active_record": records[-1] if records else None,
            "invalid_bindings": bad}


def dnm_door_records(mesh, prefixes=()):
    """Return archived door names and the two original slots where a pair shares an edge."""
    records = []
    faces, neighbors = mesh["faces"], mesh["neighbors"]
    for index, (label, first, second) in enumerate(mesh["doors"]):
        try:
            name = label.decode("gb18030")
        except UnicodeDecodeError:
            name = None
        effective = [] if name is None else [prefix + name.split("\0", 1)[0] for prefix in prefixes]
        row = {"index": index, "name": name, "label_hex": label.hex(), "effective_names": effective,
               "faces": [first, second],
               "shared_vertex_indices": [], "slots": [], "pair_state": "face_out_of_range"}
        if first < len(faces) and second < len(faces):
            shared = set(faces[first]).intersection(faces[second])
            row["shared_vertex_indices"] = sorted(shared)
            row["pair_state"] = "shared_edge_missing"
            if len(shared) == 2:
                row["pair_state"] = "shared_edge"
                for face, peer in ((first, second), (second, first)):
                    vertices = faces[face]
                    slot = next(i for i in range(3) if {vertices[i], vertices[(i + 1) % 3]} == shared)
                    raw = neighbors[face][slot]
                    state = "points_to_peer" if raw == peer else "empty" if raw == 0xffffffff else "points_elsewhere"
                    row["slots"].append({"face": face, "slot": slot, "raw_target": raw, "state": state})
        records.append(row)
    return records


def dnm_face(mesh, face_index):
    if type(face_index) is not int or not 0 <= face_index < len(mesh["faces"]):
        raise ValueError("face_index is outside the loaded mesh")
    vertices = mesh["faces"][face_index]
    slots = []
    for slot, target in enumerate(mesh["neighbors"][face_index]):
        edge = (vertices[slot], vertices[(slot + 1) % 3])
        item = {"slot": slot, "raw_target": target, "target_face": None,
                "edge_vertex_indices": edge, "reciprocal_slots": [], "shared_vertex_indices": [],
                "target_edge_slot": None, "target_edge_raw": None, "reverse_edge_state": "no_target"}
        if target != 0xffffffff:
            item["target_face"] = target
            peer_vertices, peer_slots = mesh["faces"][target], mesh["neighbors"][target]
            item["reciprocal_slots"] = [index for index, candidate in enumerate(peer_slots) if candidate == face_index]
            item["shared_vertex_indices"] = sorted(set(vertices).intersection(peer_vertices))
            peer_slot = next((index for index in range(3)
                              if set(edge) == {peer_vertices[index], peer_vertices[(index + 1) % 3]}), None)
            if peer_slot is None:
                item["reverse_edge_state"] = "shared_slot_edge_missing"
            else:
                raw = peer_slots[peer_slot]
                item.update(target_edge_slot=peer_slot, target_edge_raw=raw,
                            reverse_edge_state=("points_back" if raw == face_index else
                                                "empty" if raw == 0xffffffff else "points_elsewhere"))
        slots.append(item)
    return {"face_index": face_index, "face_count": len(mesh["faces"]), "vertex_indices": vertices,
            "vertices_xyz": [mesh["vertices"][index] for index in vertices], "neighbor_slots": slots}


def decode_drt(raw):
    """Return a validated quadtree retaining each record's unused trailing byte."""
    if len(raw) < 19 or raw[:3] != b"drt" or (len(raw) - 3) % 16:
        raise ValueError("invalid DRT records")
    trailing = raw[18::16]
    # BinaryIORectFile::get_next copies only byte 14 of each 16-byte record
    # into the runtime state. RootedRectTree's input layout uses a 16-bit word.
    if any(trailing):
        normalized = bytearray(raw)
        normalized[18::16] = bytes(len(trailing))
        tree = RootedRectTree(normalized)
    else:
        tree = RootedRectTree(raw)
    tree.serialized_trailing_bytes = trailing
    return tree


def decode_sitelist(raw, *, door_prefixes=None):
    sites = []
    trailer = None
    for line in raw.decode("ascii").splitlines():
        if trailer is not None:
            raise ValueError("unexpected site record after trailer")
        key, separator, value = line.partition(" ")
        if not separator or not value:
            raise ValueError("invalid site record")
        if key == "-1":
            if not value.isdecimal():
                raise ValueError("invalid site trailer")
            trailer = int(value)
            continue
        if not re.fullmatch(r"[0-9a-fA-F]+", key):
            raise ValueError("invalid site identifier")
        if door_prefixes is not None and (words := value.split()):
            door_prefixes.setdefault(key, []).append(words[0])
        coordinate = re.fullmatch(r"pos\[(-?\d+),(-?\d+)\]", value)
        if value.startswith("pos[") and not coordinate:
            raise ValueError("invalid site position")
        if coordinate:
            sites.append({"id": key, "xz": [int(v) for v in coordinate.groups()]})
        else:
            sites.append({"id": key, "name": value})
    if trailer is None:
        raise ValueError("missing sitelist trailer")
    return sites, trailer


def _surface_batches(raw, road):
    """Read observed framing; validate indices without guessing vertex channels."""
    data = memoryview(raw)
    count, offset = _take(data, 0, 4)
    count = int.from_bytes(count, "little")
    global_bounds = None
    if road and count:
        record, offset = _records(data, offset, "<6f", 1)
        global_bounds = record[0]
        if not all(map(math.isfinite, global_bounds)):
            raise ValueError("nonfinite road bounds")
    vertex_count = triangle_count = 0
    groups = []
    for _ in range(count):
        if not road:
            box, offset = _records(data, offset, "<6f", 1)
        sizes, offset = _records(data, offset, "<II", 1)
        nv, nt = sizes[0]
        if road:
            box, offset = _records(data, offset, "<6f", 1)
        if not all(map(math.isfinite, box[0])):
            raise ValueError("nonfinite surface bounds")
        stride = 44 if road else 24
        vertex_start = offset
        _, offset = _take(data, offset, nv * stride)
        index_start = offset
        indices, offset = _take(data, offset, nt * 6)
        if any(index >= nv for index, in struct.iter_unpack("<H", indices)):
            raise ValueError("surface triangle references a missing vertex")
        groups.append({"bounds": box[0], "vertex_start": vertex_start, "vertices": nv,
                       "vertex_stride": stride, "index_start": index_start, "triangles": nt})
        vertex_count += nv
        triangle_count += nt
    if offset != len(data):
        raise ValueError("unconsumed surface suffix")
    return {"batches": count, "vertices": vertex_count, "triangles": triangle_count,
            "global_bounds": global_bounds, "batch_layouts": groups}


_BYTE_LAYOUTS = {
    "block.byte": (65536, 1), "grass.byte": (65536, 1), "grass2.byte": (65536, 1),
    "beach.byte": (65536, 1), "shoal.byte": (65536, 1), "water.byte": (256, 1),
    "color.dword": (65536, 4), "vtx33.byte": (1089, 24), "hole.bits": (8192, 1),
}


def load_scene_resource(relative_path: str, raw: bytes):
    """Load structured source data; opaque files return their original bytes.

    DNM returns decoded geometry, links, and extension records. DAR, DRT and
    terrain return their queryable reader objects. XML returns its Element.
    Layer dictionaries include a memoryview of their serialised contents.
    """
    path = PurePosixPath(relative_path.replace("\\", "/"))
    name, suffix = path.name.lower(), path.suffix.lower()
    if suffix == ".dnm":
        return decode_dnm(raw)
    if suffix == ".drt":
        return decode_drt(raw)
    if suffix == ".dar":
        relations = AreaRelations(raw)
        relations.serialized_edges = tuple(struct.iter_unpack("<QQ", memoryview(raw)[3:]))
        return relations
    if name == "height.float":
        return TerrainHeight(raw)
    if suffix == ".xml":
        try:
            return ET.fromstring(raw)
        except (ET.ParseError, LookupError) as exc:
            raise ValueError(f"invalid scene XML: {exc}") from exc
    if name == "sitelist.txt":
        prefixes = {}
        sites, trailer = decode_sitelist(raw, door_prefixes=prefixes)
        return {"kind": "site_list", "status": "parsed", "sites": sites, "trailer": trailer,
                "door_prefixes": prefixes, "lines_raw": raw.decode("ascii").splitlines()}
    if suffix == ".rcu":
        if not raw.endswith(b"\0") or b"\0" in raw[:-1] or not raw[:-1].isascii():
            raise ValueError("unsupported RCU layout")
        return {"kind": "rcu", "status": "partial", "text": raw[:-1].decode("ascii")}
    if name == "bits_alpha.byte":
        mask, _ = _take(raw, 0, 4)
        mask = int.from_bytes(mask, "little")
        layers = [i for i in range(32) if mask & (1 << i)]
        if len(raw) != 4 + len(layers) * 65536:
            raise ValueError("alpha mask and layer byte count disagree")
        return {"kind": "alpha_layers", "status": "partial", "mask": mask,
                "set_bits": layers, "bytes_per_layer": 65536, "payload": memoryview(raw)[4:]}
    if name == "beaches.byte" or re.fullmatch(r"roaddata\d+\.byte", name):
        road = name != "beaches.byte"
        return {"kind": "road_mesh" if road else "beach_mesh", "status": "partial",
                **_surface_batches(raw, road), "payload": memoryview(raw)}
    if re.fullmatch(r"srcterraindata\d+\.byte", name):
        count, _ = _take(raw, 0, 4)
        count = int.from_bytes(count, "little")
        if len(raw) != 4 + 20 * count:
            raise ValueError("source terrain record count disagrees with length")
        return {"kind": "source_terrain", "status": "partial", "records": count, "stride": 20,
                "payload": memoryview(raw)[4:]}
    if name in _BYTE_LAYOUTS:
        count, stride = _BYTE_LAYOUTS[name]
        if name == "grass2.byte" and not raw:
            count = 0
        if len(raw) != count * stride:
            raise ValueError(f"unexpected {name} length: {len(raw)}")
        result = {"kind": name, "status": "parsed" if name == "block.byte" else "partial",
                  "records": count, "stride": stride, "payload": memoryview(raw)}
        if name == "vtx33.byte":
            values = [height for height, in struct.iter_unpack("<f20x", raw)]
            if not all(map(math.isfinite, values)):
                raise ValueError("nonfinite terrain vertex height")
            result.update(heights=[values[i:i + 33] for i in range(0, count, 33)],
                          grid_width=33, grid_step=8, height_range=[min(values), max(values)])
        return result
    return raw


def parse_scene_resource(relative_path: str, raw: bytes):
    """Summarize the same decoded structure as load_scene_resource for JSON."""
    return describe_scene_resource(load_scene_resource(relative_path, raw))


def terrain_alpha_slots(alpha, layer_xml):
    """Pair each serialized alpha block with the same numeric slot in layer.xml."""
    if alpha["kind"] != "alpha_layers" or layer_xml.tag != "Root":
        raise ValueError("expected alpha blocks and a layer.xml Root")
    layers = layer_xml.find("Layers")
    if layers is None:
        raise ValueError("missing Layers in layer.xml")
    by_index = {}
    for element in layers.findall("Layer"):
        raw_index = element.findtext("Index", "")
        if not re.fullmatch(r"[0-9]{1,2}", raw_index) or not 0 <= (index := int(raw_index)) < 32:
            raise ValueError(f"invalid terrain layer index: {raw_index!r}")
        if index in by_index:
            raise ValueError(f"duplicate terrain layer index: {index}")
        by_index[index] = {child.tag: child.text or "" for child in element if child.tag != "Index"}
    for ordinal, index in enumerate(alpha["set_bits"]):
        start = ordinal * alpha["bytes_per_layer"]
        yield {"index": index, "descriptor": by_index.get(index),
               "samples": alpha["payload"][start:start + alpha["bytes_per_layer"]]}


def describe_scene_resource(obj):
    """Summarize an already loaded scene object without reading its bytes again."""
    if isinstance(obj, bytes):
        return {"kind": "bytes", "status": "raw", "length": len(obj)}
    if isinstance(obj, RootedRectTree):
        return {"kind": "drt", "status": "parsed", "nodes": len(obj.nodes), "root_width": obj.root.width,
                "nonzero_trailing_bytes": sum(v != 0 for v in obj.serialized_trailing_bytes)}
    if isinstance(obj, AreaRelations):
        return {"kind": "dar", "status": "parsed", "directed_edges": len(obj.edges)}
    if isinstance(obj, TerrainHeight):
        return {"kind": "terrain_height", "status": "parsed", "version": 100,
                "populated_tiles": len(obj.tiles), "samples_per_tile": 65536}
    if isinstance(obj, ET.Element):
        return {"kind": "xml", "status": "parsed", "root": obj.tag,
                "children": sorted({node.tag for node in obj}), "elements": sum(1 for _ in obj.iter())}
    if "nonreciprocal_edges" in obj:
        issues = obj["nonreciprocal_edges"]
        return {"kind": "dnm", "status": "partial" if issues else "parsed",
                "vertices": len(obj["vertices"]), "triangles": len(obj["faces"]),
                "links": len(obj["links"]), "bounds": list(obj["bounds"]),
                "logic_records": len(obj["logic"]), "doors": len(obj["doors"]),
                "nonreciprocal_edges": len(issues)}
    return {key: value for key, value in obj.items()
            if key not in ("payload", "batch_layouts", "heights", "door_prefixes", "lines_raw")}
