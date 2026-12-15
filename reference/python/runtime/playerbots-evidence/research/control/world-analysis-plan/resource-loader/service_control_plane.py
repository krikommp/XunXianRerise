"""Standalone offline XCLS2/CAAFS/GMS/GSDB control-plane codec and state machine."""

import hashlib
import json
from pathlib import Path
import struct
from typing import Any

from player_save_codec import decode_player_save, encode_player_save, relocate_player_save, resolve_player_landing


CAAFS_ALLOC_CMD = 0x03
GMS_WANT_CLS_CMD = 0x22
CLS_PLAYER_ACCEPTED_CMD = 0x19
APP_CHANNEL_MAP = {0x66: 0xC9, 0x67: 0xCA}
GMS_ROUTE_INDEX = 0x1E
CURRENT_GZS_ROUTE_INDEX = 0xFF
MAX_EXPLICIT_GZS_INDEX = 0x33

LOGIN_OPCODE = 3
SELECT_CHAR_OPCODE = 4
ENTER_LINE_OPCODE = 5
RETURN_CHAR_SELECT_OPCODE = 6
LOGOUT_OPCODE = 7


class ControlPlaneProtocolError(ValueError):
    """Raised when a native control-plane frame fails structural or bounds checks."""


def encode_caafs_alloc(corr_id: int, ip: int = 0, route_password: int = 0, network_type: int = 0) -> bytes:
    """Encode a 14-byte CAAFS allocation frame: 03 + corr_id:u32LE + ip:u32LE + pwd:u32LE + net:u8."""
    return struct.pack(
        "<BIIIB",
        CAAFS_ALLOC_CMD,
        corr_id & 0xFFFFFFFF,
        ip & 0xFFFFFFFF,
        route_password & 0xFFFFFFFF,
        network_type & 0xFF,
    )


def decode_caafs_alloc(raw: bytes) -> dict[str, int]:
    """Decode a 14-byte CAAFS allocation frame."""
    if len(raw) != 14 or raw[0] != CAAFS_ALLOC_CMD:
        raise ControlPlaneProtocolError("invalid CAAFS ALLOC frame (expected 14 bytes starting with 0x03)")
    cmd, corr_id, ip, route_password, network_type = struct.unpack("<BIIIB", raw)
    return {
        "cmd": cmd,
        "corr_id": corr_id,
        "ip": ip,
        "route_password": route_password,
        "network_type": network_type,
    }


def encode_gms_want_cls(client_id: int, route_password: int) -> bytes:
    """Encode a 9-byte GMS_CLS_CLIENTWANTCLS_T frame: 0x22 + clientID:i32LE + routePassword:u32LE."""
    return struct.pack("<BiI", GMS_WANT_CLS_CMD, int(client_id), route_password & 0xFFFFFFFF)


def decode_gms_want_cls(raw: bytes) -> dict[str, int]:
    """Decode a 9-byte GMS_CLS_CLIENTWANTCLS_T frame."""
    if len(raw) != 9 or raw[0] != GMS_WANT_CLS_CMD:
        raise ControlPlaneProtocolError("invalid GMS_CLS_CLIENTWANTCLS_T frame (expected 9 bytes starting with 0x22)")
    cmd, client_id, route_password = struct.unpack("<BiI", raw)
    return {"cmd": cmd, "client_id": client_id, "route_password": route_password}


def encode_cls_accepted_ext(client_id: int, route_password: int) -> bytes:
    """Encode the 8-byte TLS ext plaintext required by CLS2_I ACCEPTED: LE32(clientID) || LE32(routePassword)."""
    return struct.pack("<iI", int(client_id), route_password & 0xFFFFFFFF)


def decode_cls_accepted_ext(raw: bytes) -> dict[str, int]:
    """Decode the 8-byte CLS2_I ACCEPTED ext payload."""
    if len(raw) != 8:
        raise ControlPlaneProtocolError("ext info bad size (expected exactly 8 bytes)")
    client_id, route_password = struct.unpack("<iI", raw)
    return {"client_id": client_id, "route_password": route_password}


def encode_cls_player_accepted(result: int, client_id: int) -> bytes:
    """Encode the 6-byte CLS->GMS Player accepted frame: 0x19 + result:u8 + clientID:i32LE."""
    return struct.pack("<BBi", CLS_PLAYER_ACCEPTED_CMD, result & 0xFF, int(client_id))


def decode_cls_player_accepted(raw: bytes) -> dict[str, int]:
    """Decode a 6-byte CLS->GMS Player accepted frame."""
    if len(raw) != 6 or raw[0] != CLS_PLAYER_ACCEPTED_CMD:
        raise ControlPlaneProtocolError("invalid CLS Player accepted frame (expected 6 bytes starting with 0x19)")
    cmd, result, client_id = struct.unpack("<BBi", raw)
    return {"cmd": cmd, "result": result, "client_id": client_id}


def route_cls_app_packet(raw: bytes, current_gzs_index: int | None = None) -> dict[str, Any]:
    """Route an app-layer frame according to XCLS2 0x8055b70 / 0x8055920 rules."""
    if len(raw) < 2:
        raise ControlPlaneProtocolError("app packet shorter than 2 routing bytes")
    channel_byte, route_idx = raw[0], raw[1]
    if channel_byte not in APP_CHANNEL_MAP:
        raise ControlPlaneProtocolError(f"unsupported XCLS2 app channel byte: 0x{channel_byte:02x}")
    mapped_cmd = APP_CHANNEL_MAP[channel_byte]
    if route_idx == GMS_ROUTE_INDEX:
        target_kind, resolved_gzs = "gms", None
    elif route_idx == CURRENT_GZS_ROUTE_INDEX:
        if current_gzs_index is None:
            raise ControlPlaneProtocolError("0xff route requested without an active gzs_index")
        target_kind, resolved_gzs = "gzs", int(current_gzs_index)
    elif 0 <= route_idx <= MAX_EXPLICIT_GZS_INDEX:
        target_kind, resolved_gzs = "gzs", int(route_idx)
    else:
        raise ControlPlaneProtocolError(f"unsupported XCLS2 service route index: 0x{route_idx:02x}")
    return {
        "app_channel": channel_byte,
        "forward_cmd": mapped_cmd,
        "route_index": route_idx,
        "target": "gms" if target_kind == "gms" else f"gzs:{resolved_gzs}",
        "target_kind": target_kind,
        "gzs_index": resolved_gzs,
        "payload": raw[2:],
    }


def build_gms_command_packet(opcode: int, body: dict[str, Any], *, channel: int = 0x66) -> bytes:
    """Build a plaintext routed GMS payload (`<channel> 1e <opcode> <utf8-json>`)."""
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return bytes([channel, GMS_ROUTE_INDEX, opcode & 0xFF]) + encoded


class OfflineControlPlane:
    """Pure-Python offline control plane uniting XCLS2 admission, GMS session fencing, and v11 persistence."""

    def __init__(self, *, save_dir: Path | str | None = None, safe_default_xyz=(596.922, 5.0, 631.924)):
        self.save_dir = Path(save_dir) if save_dir is not None else None
        if self.save_dir is not None:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        self.safe_default_xyz = list(safe_default_xyz)
        self.cls_routes: dict[int, dict[str, Any]] = {}
        self.gms_sessions: dict[int, dict[str, Any]] = {}
        self.account_owners: dict[int, int] = {}
        self._memory_saves: dict[str, bytes] = {}
        self._next_corr_id = 100

    def allocate_caafs(self, *, ip: int = 0, route_password: int = 0, network_type: int = 0) -> dict[str, Any]:
        corr_id = self._next_corr_id
        self._next_corr_id += 1
        frame = encode_caafs_alloc(corr_id, ip=ip, route_password=route_password, network_type=network_type)
        decoded = decode_caafs_alloc(frame)
        return {"frame_hex": frame.hex(), "decoded": decoded}

    def gms_want_cls(self, client_id_or_frame: int | bytes, route_password: int | None = None,
                     *, gzs_index: int | None = None) -> dict[str, Any]:
        if isinstance(client_id_or_frame, (bytes, bytearray)):
            parsed = decode_gms_want_cls(bytes(client_id_or_frame))
            client_id = parsed["client_id"]
            pwd = parsed["route_password"]
            frame = bytes(client_id_or_frame)
        else:
            if route_password is None:
                raise ControlPlaneProtocolError("route_password is required")
            client_id = int(client_id_or_frame)
            pwd = int(route_password) & 0xFFFFFFFF
            frame = encode_gms_want_cls(client_id, pwd)
        self.cls_routes[client_id] = {
            "client_id": client_id,
            "route_password": pwd,
            "state": 1,  # pending admission
            "gzs_index": gzs_index,
        }
        return {"frame_hex": frame.hex(), "client_id": client_id, "route_password": pwd, "state": 1}

    def cls_accept_slot(self, ext_bytes: bytes) -> dict[str, Any]:
        if len(ext_bytes) != 8:
            return {"accepted": False, "close_reason": 2, "reason": "ext_info_bad_size"}
        parsed = decode_cls_accepted_ext(ext_bytes)
        client_id = parsed["client_id"]
        route = self.cls_routes.get(client_id)
        if route is None:
            return {"accepted": False, "close_reason": 3, "reason": "clientid_not_exist"}
        if route["state"] != 1:
            return {"accepted": False, "close_reason": 4, "reason": "route_state_invalid"}
        if route["route_password"] != parsed["route_password"]:
            return {"accepted": False, "close_reason": 2, "reason": "route_password_mismatch"}
        route["state"] = 2  # accepted
        notify = encode_cls_player_accepted(0, client_id)
        self.gms_sessions[client_id] = {
            "client_id": client_id,
            "state": "ONLINE_BOUND",
            "account_id": None,
            "owner_generation": 0,
            "selected_only_id": None,
            "gzs_index": route.get("gzs_index"),
            "scene_id": None,
        }
        return {
            "accepted": True,
            "client_id": client_id,
            "route_state": 2,
            "gms_notify_hex": notify.hex(),
            "gms_notify_bytes": len(notify),
        }

    def _save_path(self, only_id_str: str) -> Path | None:
        if self.save_dir is None:
            return None
        return self.save_dir / f"{only_id_str}.v11.bin"

    def write_v11_save(self, only_id_str: str, blob: bytes) -> dict[str, Any]:
        path = self._save_path(only_id_str)
        if path is not None:
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(blob)
            tmp.replace(path)
        self._memory_saves[only_id_str] = blob
        return {
            "only_id": only_id_str,
            "stream_bytes": len(blob),
            "stream_sha256": hashlib.sha256(blob).hexdigest(),
            "persisted_to_disk": path is not None,
        }

    def read_v11_save(self, only_id_str: str) -> bytes | None:
        path = self._save_path(only_id_str)
        if path is not None and path.is_file():
            return path.read_bytes()
        return self._memory_saves.get(only_id_str)

    def _check_owner_fence(self, session: dict[str, Any], account_id: int, owner_generation: int) -> None:
        current_owner = self.account_owners.get(account_id)
        if current_owner is not None and owner_generation <= current_owner and session.get("owner_generation") != owner_generation:
            raise ControlPlaneProtocolError(
                f"fenced: account {account_id} owned by generation {current_owner}, got {owner_generation}"
            )
        if owner_generation < session.get("owner_generation", 0):
            raise ControlPlaneProtocolError(
                f"fenced: stale owner_generation {owner_generation} < {session['owner_generation']}"
            )
        self.account_owners[account_id] = max(current_owner or 0, owner_generation)
        session["owner_generation"] = owner_generation

    def route_and_dispatch(self, client_id: int, app_packet: bytes, *, owner_generation: int = 1,
                           resolved_entry_xyz: list[float] | None = None,
                           preserved_save: bytes | None = None, checkpoint_entry: bool = False) -> dict[str, Any]:
        route = self.cls_routes.get(client_id)
        if route is None or route["state"] != 2:
            raise ControlPlaneProtocolError(f"client {client_id} has not completed CLS ACCEPTED")
        routed = route_cls_app_packet(app_packet, current_gzs_index=route.get("gzs_index"))
        if routed["target_kind"] != "gms":
            return {"routed": routed, "handled_by": "gzs_forward"}
        payload = routed["payload"]
        if not payload:
            raise ControlPlaneProtocolError("empty GMS payload")
        opcode = payload[0]
        body = json.loads(payload[1:].decode("utf-8")) if len(payload) > 1 else {}
        session = self.gms_sessions[client_id]

        if opcode == LOGIN_OPCODE:
            account_id = int(body["account_id"])
            self._check_owner_fence(session, account_id, owner_generation)
            session["account_id"] = account_id
            session["state"] = "LOGGED_IN"
            return {"opcode": LOGIN_OPCODE, "state": "LOGGED_IN", "account_id": account_id,
                    "owner_generation": owner_generation}

        account_id = session.get("account_id")
        if account_id is None:
            raise ControlPlaneProtocolError("client must LOGIN before other GMS commands")
        self._check_owner_fence(session, account_id, owner_generation)

        if opcode == SELECT_CHAR_OPCODE:
            only_id_str = str(int(body["only_id"]))
            session["selected_only_id"] = only_id_str
            session["state"] = "CHAR_SELECTED"
            return {"opcode": SELECT_CHAR_OPCODE, "state": "CHAR_SELECTED", "only_id": only_id_str}

        if opcode == ENTER_LINE_OPCODE:
            only_id_str = session.get("selected_only_id")
            if not only_id_str:
                raise ControlPlaneProtocolError("select_char required before enter_line")
            gzs_index = int(body["gzs_index"])
            scene_id = int(body["scene_id"])
            existing = self.read_v11_save(only_id_str)
            if checkpoint_entry and (preserved_save is None or resolved_entry_xyz is None):
                raise ControlPlaneProtocolError("entry checkpoint requires a resolved save and position")
            if existing is None or checkpoint_entry:
                xyz = resolved_entry_xyz if resolved_entry_xyz is not None else body.get("position_xyz", self.safe_default_xyz)
                blob = preserved_save if preserved_save is not None else encode_player_save(
                    only_id=int(only_id_str), account_id=account_id,
                    scene_id=scene_id, gzs_index=gzs_index, position_xyz=xyz,
                )
                self.write_v11_save(only_id_str, blob)
            elif resolved_entry_xyz is not None:
                xyz = resolved_entry_xyz
            else:
                decoded = decode_player_save(existing)
                safe_fields = decoded["safe_fields"]
                xyz = [safe_fields["last_pos_x"], safe_fields["last_pos_y"], safe_fields["last_pos_z"]]
            route["gzs_index"] = gzs_index
            session["gzs_index"] = gzs_index
            session["scene_id"] = scene_id
            session["state"] = "IN_WORLD"
            return {
                "opcode": ENTER_LINE_OPCODE, "state": "IN_WORLD",
                "only_id": only_id_str, "gzs_index": gzs_index, "scene_id": scene_id,
                "spawn_xyz": xyz,
            }

        if opcode in (RETURN_CHAR_SELECT_OPCODE, LOGOUT_OPCODE):
            only_id_str = session.get("selected_only_id")
            if not only_id_str:
                raise ControlPlaneProtocolError("no active character to save")
            scene_id = int(body.get("scene_id", session.get("scene_id") or 0))
            gzs_index = int(body.get("gzs_index", session.get("gzs_index") or 0))
            xyz = body.get("position_xyz", self.safe_default_xyz)
            raw_atbs = body.get("safe_atbs")
            safe_atbs = {int(k): v for k, v in raw_atbs.items()} if isinstance(raw_atbs, dict) else raw_atbs
            if preserved_save is not None:
                identity = decode_player_save(preserved_save)["identity"]
                if identity != {"only_id": int(only_id_str), "account_id": account_id}:
                    raise ControlPlaneProtocolError("saved character identity mismatch")
                blob = relocate_player_save(preserved_save, scene_id=scene_id, gzs_index=gzs_index, position_xyz=xyz)
            else:
                blob = encode_player_save(
                    only_id=int(only_id_str), account_id=account_id,
                    scene_id=scene_id, gzs_index=gzs_index, position_xyz=xyz,
                    total_play_time=int(body.get("total_play_time", 0)),
                    last_leave_time=int(body.get("last_leave_time", 0)),
                    safe_atbs=safe_atbs,
                )
            save_receipt = self.write_v11_save(only_id_str, blob)
            session["scene_id"] = None
            session["state"] = "LOGGED_OUT" if opcode == LOGOUT_OPCODE else "CHAR_SELECT"
            return {
                "opcode": opcode, "state": session["state"], "only_id": only_id_str,
                "save": save_receipt,
            }

        raise ControlPlaneProtocolError(f"unsupported GMS opcode: {opcode}")

    def restore_and_land(
        self,
        snapshot: Any,
        only_id: int | str,
        *,
        fallback_scene_id: int | None = None,
        fallback_xyz: list[float] | tuple[float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Load persisted v11 stream and resolve landing against an independent resident snapshot."""
        only_id_str = str(int(only_id))
        blob = self.read_v11_save(only_id_str)
        if blob is None:
            raise ControlPlaneProtocolError(f"no saved v11 stream for only_id {only_id_str}")
        decoded = decode_player_save(blob)
        landing = resolve_player_landing(
            snapshot, decoded,
            fallback_scene_id=fallback_scene_id,
            fallback_xyz=fallback_xyz,
        )
        return {"only_id": only_id_str, "decoded": decoded, "landing": landing}
